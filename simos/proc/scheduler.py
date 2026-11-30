"""Escalonador de CPU: filas de prioridade + Round-Robin (e algoritmos para comparação).

Um passo do escalonador = 1 ms do relógio do sistema = 1 instrução da thread em
execução, e cada instrução faz uma referência à memória virtual (Etapa 4). Ordem
dentro de um passo:

  1. chegadas (NOVO → PRONTO) e fins de E/S (BLOQUEADO → PRONTO);
  2. envelhecimento (aging), se ligado;
  3. preempção: uma thread pronta de prioridade maior tira a atual da CPU;
  4. despacho: a melhor thread pronta vai para a CPU (troca de contexto);
  5. fronteira de instrução: syscall agendada / aleatória → BLOQUEADO (E/S);
     pedido de mutex ocupado → BLOQUEADO (aguardando mutex); o despacho se repete;
  6. a instrução executa (referência à memória, page fault, LRU...);
  7. fim da região crítica (unlock), fim do burst (CONCLUÍDO) ou fim do quantum
     (volta para o fim da fila do seu nível).

Prioridade: número menor = mais prioritário (0 crítica, 1 alta, 2 baixa...).
"""

from dataclasses import dataclass

from .sync import Mutex, find_cycle
from .thread import ABORTED, BLOCKED, DONE, NEW, READY, RUNNING, Syscall, priority_label

ALGORITHMS = {
    # chave: (rótulo, usa prioridade, critério, quantum (RR), preemptivo)
    "priority_rr": ("Prioridade + Round-Robin", True, "prio", True, True),
    "priority": ("Prioridade preemptiva", True, "prio", False, True),
    "priority_np": ("Prioridade não preemptiva", True, "prio", False, False),
    "rr": ("Round-Robin", False, "fifo", True, False),
    "fcfs": ("FCFS", False, "fifo", False, False),
    "sjf": ("SJF (não preemptivo)", False, "sjf", False, False),
    "srtf": ("SRTF (SJF preemptivo)", False, "sjf", False, True),
}
ALIASES = {
    "priority_rr": "priority_rr", "priority-rr": "priority_rr", "prioridade_rr": "priority_rr", "prr": "priority_rr",
    "priority+rr": "priority_rr", "priority": "priority", "prioridade": "priority",
    "priority_np": "priority_np", "prioridade_np": "priority_np", "rr": "rr", "round-robin": "rr",
    "round_robin": "rr", "fcfs": "fcfs", "fifo": "fcfs", "sjf": "sjf", "srtf": "srtf",
}
MAX_STEPS = 100_000


def normalize(name: str) -> str:
    key = ALIASES.get(name.lower())
    if key is None:
        raise ValueError(f"algoritmo desconhecido: '{name}' (use {', '.join(ALGORITHMS)})")
    return key


@dataclass
class Event:
    t: int
    kind: str
    text: str
    thread: object | None = None


@dataclass
class Segment:
    start: int
    thread: object | None  # None = CPU ociosa
    end: int | None = None
    reason: str = ""


@dataclass
class StepInfo:
    start: int
    end: int
    thread: object | None
    events: list[Event]
    info: object | None = None  # retorno do executor (página, resultado do acesso)


@dataclass
class ThreadMetrics:
    thread: object
    arrival: int
    burst: int
    completion: int | None
    wait: int
    response: int | None
    blocked: int
    faults: int
    aborted: bool

    @property
    def turnaround(self) -> int | None:
        return None if self.completion is None else self.completion - self.arrival


class Scheduler:
    def __init__(self, clock, algorithm: str = "priority_rr", quantum: int = 2, aging: int = 0,
                 executor=None, io_handler=None, on_exit=None, on_abort=None):
        self.clock = clock
        self.algorithm = normalize(algorithm)
        self.quantum = quantum
        self.aging = aging
        self.executor = executor  # executa 1 instrução (e avança o relógio); None = só o relógio
        self.io_handler = io_handler  # syscalls com arquivo: (thread, syscall) -> (ok, mensagem)
        self.on_exit = on_exit  # processo terminou normalmente
        self.on_abort = on_abort  # processo encerrado à força (SIGSEGV, OOM, deadlock)
        self.threads: list = []
        self.ready: list = []
        self.running = None
        self.last = None
        self.mutexes: dict[str, Mutex] = {}
        self.segments: list[Segment] = []
        self.events: list[Event] = []
        self._seg: Segment | None = None
        self._ev: list[Event] = []
        self._seq = 0
        self.stats = dict(switches=0, process_switches=0, thread_switches=0, busy=0, idle=0, preemptions=0,
                          quantum_expirations=0, deadlocks=0, mutex_waits=0, start=None)

    # ================================================================ configuração
    @property
    def label(self) -> str:
        return ALGORITHMS[self.algorithm][0]

    @property
    def uses_priority(self) -> bool:
        return ALGORITHMS[self.algorithm][1]

    @property
    def uses_quantum(self) -> bool:
        return ALGORITHMS[self.algorithm][3]

    @property
    def preemptive(self) -> bool:
        return ALGORITHMS[self.algorithm][4]

    def configure(self, algorithm: str | None = None, quantum: int | None = None, aging: int | None = None) -> None:
        if algorithm is not None:
            self.algorithm = normalize(algorithm)
        if quantum is not None:
            if quantum <= 0:
                raise ValueError("o quantum deve ser maior que zero")
            self.quantum = quantum
        if aging is not None:
            if aging < 0:
                raise ValueError("o aging deve ser >= 0 (0 = desligado)")
            self.aging = aging

    def describe(self) -> str:
        text = self.label + (f" | quantum {self.quantum} ms" if self.uses_quantum else "")
        return text + (f" | aging a cada {self.aging} ms" if self.aging else "")

    # ================================================================ filas
    def _key(self, t):
        crit = ALGORITHMS[self.algorithm][2]
        if crit == "prio":
            return (t.effective_priority, t.seq)
        if crit == "sjf":
            return (t.remaining, t.seq)
        return (t.seq,)

    def _better(self, a, b) -> bool:
        """a deve tirar b da CPU? (só o critério principal; empate não preempta)."""
        return self._key(a)[0] < self._key(b)[0] if len(self._key(a)) > 1 else False

    def queues(self) -> dict[int, list]:
        """Fila de pronto agrupada por nível de prioridade (na ordem de atendimento)."""
        levels: dict[int, list] = {}
        for t in sorted(self.ready, key=self._key):
            levels.setdefault(t.effective_priority if self.uses_priority else 0, []).append(t)
        return dict(sorted(levels.items()))

    def _emit(self, now: int, kind: str, text: str, thread=None) -> None:
        e = Event(now, kind, text, thread)
        self._ev.append(e)
        self.events.append(e)

    def _set(self, t, state: str, now: int, reason: str = "") -> None:
        t.set_state(state, now, reason)
        proc = t.proc
        states = [x.state for x in proc.threads]
        if all(s in (DONE, ABORTED) for s in states):
            proc.state = ABORTED if ABORTED in states else DONE
        elif RUNNING in states:
            proc.state = RUNNING
        elif READY in states:
            proc.state = READY
        elif all(s in (NEW, DONE, ABORTED) for s in states):
            proc.state = NEW
        else:
            proc.state = BLOCKED

    def _enqueue(self, t, now: int, reason: str = "") -> None:
        """Entra no fim da fila de pronto; `now` é o instante do evento (chegada, fim da E/S...)."""
        self._seq += 1
        t.seq = self._seq
        t.ready_since = now
        self._set(t, READY, now, reason)
        self.ready.append(t)

    # ================================================================ processos
    def add_process(self, proc, threads: list) -> None:
        proc.threads = threads
        for t in threads:
            self.threads.append(t)
        self._set(threads[0], NEW, self.clock.now)
        self._admit_and_wake(self.clock.now, announce=False)

    def pending(self) -> bool:
        return any(not t.finished for t in self.threads)

    def forget(self, proc, reason: str = "encerrado") -> None:
        """Retira todas as threads do processo (encerramento forçado), liberando os mutexes."""
        now = self.clock.now
        for t in proc.threads:
            if t.finished:
                continue
            if t in self.ready:
                self.ready.remove(t)
            if t.waiting_mutex is not None:
                m = t.waiting_mutex
                m.waiters = type(m.waiters)(w for w in m.waiters if w[0] is not t)
                t.waiting_mutex = None
            for m in list(t.held):
                self._release(t, m, now)
            if self.running is t:
                self._close(now, f"Encerrado: {reason}")
                self.running = None
            t.blocked_until = None
            t.completion, t.end_reason = now, reason
            self._set(t, ABORTED, now, reason)

    def abort(self, proc, reason: str) -> None:
        self.forget(proc, reason)
        self._emit(self.clock.now, "abort", f"[t={self.clock.now}ms] Processo '{proc.name}' (PID {proc.pid}) "
                                            f"ENCERRADO pelo kernel: {reason}")
        if self.on_abort:
            self.on_abort(proc, reason)

    # ================================================================ eventos de tempo
    def _admit_and_wake(self, now: int, announce: bool = True) -> None:
        for t in self.threads:
            if t.state == NEW and t.arrival <= now:
                self._enqueue(t, t.arrival, "admitido")
                if announce and t.arrival > 0:
                    self._emit(now, "admit", f"[{now}ms] Chegada: {t.label} ({t.proc.name}) -> NOVO -> PRONTO")
        woken = sorted((t for t in self.threads if t.state == BLOCKED and t.blocked_until is not None
                        and t.blocked_until <= now), key=lambda t: (t.blocked_until, t.seq))
        for t in woken:
            device, at = t.block_reason, t.blocked_until
            t.blocked_until, t.block_reason = None, ""
            self._enqueue(t, at, f"fim da {device}")
            self._emit(now, "io_done", f"[{now}ms] Evento E/S: {t.label} encerra {device} -> "
                                       "Estado BLOQUEADO -> PRONTO", t)

    def _age(self, now: int) -> None:
        if not self.aging or not self.uses_priority:
            return
        for t in self.ready:
            # Só envelhece quem está preterido: há outra thread pronta/rodando de prioridade melhor.
            others = [x.effective_priority for x in self.ready if x is not t]
            if self.running is not None:
                others.append(self.running.effective_priority)
            starving = others and min(others) < t.effective_priority
            if starving and now - t.ready_since >= self.aging * (t.boost + 1):
                t.boost += 1
                self._emit(now, "aging", f"[{now}ms] Aging: {t.label} espera há {now - t.ready_since} ms -> "
                                         f"prioridade {t.effective_priority + 1} -> {t.effective_priority}", t)

    # ================================================================ CPU
    def _open(self, now: int, thread) -> None:
        if self._seg is not None and self._seg.thread is thread and thread is None:
            return
        self._seg = Segment(now, thread)

    def _close(self, now: int, reason: str = "") -> None:
        if self._seg is not None:
            self._seg.end, self._seg.reason = now, reason
            if self._seg.end > self._seg.start:
                self.segments.append(self._seg)
            self._seg = None

    def dispatch_now(self, thread) -> bool:
        """Põe uma thread pronta específica na CPU (run_simulation --process), se a CPU estiver livre."""
        if self.running is not None or thread not in self.ready:
            return False
        self._dispatch(self.clock.now, thread)
        return True

    def _dispatch(self, now: int, chosen=None) -> None:
        t = chosen or min(self.ready, key=self._key)
        self.ready.remove(t)
        if self._seg is not None and self._seg.thread is None:
            self._close(now, "fim da ociosidade")
        self._set(t, RUNNING, now, "despachado")
        t.quantum_left = self.quantum
        if t.first_run is None:
            t.first_run = now
        if self.last is not t:
            self.stats["switches"] += 1
            if self.last is not None and self.last.proc is t.proc:
                self.stats["thread_switches"] += 1
            else:
                self.stats["process_switches"] += 1
            self._emit(now, "dispatch", f"[t={now}ms] Escalonador despacha {t.label} ({t.proc.name}, prioridade "
                                        f"{t.effective_priority}) -> PRONTO -> EXECUTANDO [troca de contexto]", t)
        self.last = t
        self.running = t
        self._open(now, t)

    def _block(self, t, now: int, reason: str, segment_reason: str) -> None:
        t.boost = 0  # a promoção do aging vale só até a thread deixar a CPU
        self._set(t, BLOCKED, now, reason)
        self._close(now, segment_reason)
        self.running = None

    def _boundary(self, t, now: int) -> bool:
        """Ações agendadas para o início da próxima instrução. True = a thread saiu da CPU."""
        for sc in t.syscalls:
            if not sc.done and sc.at <= t.cpu:
                sc.done = True
                return self._syscall(t, sc, now)
        if t.random_io and t._checked_cpu != t.cpu:
            t._checked_cpu = t.cpu
            r = t.random_io
            if t.cpu > 0 and r.fired < r.max_events and not t.in_critical() and t.rng_io.random() < r.probability:
                r.fired += 1
                sc = Syscall("read_disk", t.cpu, t.rng_io.randint(2, 5))
                sc.done = True
                t.syscalls.append(sc)
                self._emit(now, "random", f"[t={now}ms] Evento aleatório: {t.label} dispara uma syscall de E/S", t)
                return self._syscall(t, sc, now, random_event=True)
        for c in t.criticals:
            if not c.acquired and c.at <= t.cpu:
                return self._lock(t, c, now)
        return False

    def _syscall(self, t, sc: Syscall, now: int, random_event: bool = False) -> bool:
        t.io_calls += 1
        detail = ""
        if sc.file and self.io_handler is not None:
            ok, detail = self.io_handler(t, sc)
            if not ok:
                self._emit(now, "syscall_denied", f"[t={now}ms] [SYSCALL NEGADA]: {t.label} — {sc.kind} '{sc.file}': {detail}. "
                                                  "A chamada retorna erro e a thread continua (sem bloqueio).", t)
                return False
        until = now + sc.duration
        t.blocked_until, t.block_reason = until, sc.device
        lines = [f"[SYSCALL DETECTADA]: {t.label} atingiu a instrução de {sc.verb} agendada para t={sc.at}ms"
                 + (f" de CPU ({detail})" if detail else " de CPU!"),
                 f"- Mudança de Estado: EXECUTANDO -> BLOQUEADO ({sc.device}).",
                 f"- Tempo de Retorno Previsto do Bloqueio: {sc.duration}ms (Desbloqueio em t={until}ms).",
                 "- CPU liberada -> Escalonador seleciona próximo processo da Fila de Pronto."]
        self._emit(now, "syscall", "\n".join(lines), t)
        self._block(t, now, f"syscall {sc.kind}" + (" (aleatória)" if random_event else ""),
                    f"Dispara Syscall{' aleatória' if random_event else ''} -> Estado BLOQUEADO (até t={until}ms)")
        return True

    def _lock(self, t, c, now: int) -> bool:
        m = self.mutexes.setdefault(c.mutex, Mutex(c.mutex))
        head = f"[t={now}ms] Thread {t.name} ({'PID ' + str(t.proc.pid)}) tenta acessar Região Crítica ('{m.name}')."
        if m.owner is None or m.owner is t:
            m.owner = t
            m.acquisitions += 1
            c.acquired = True
            if m not in t.held:
                t.held.append(m)
            self._emit(now, "mutex_acquire", f"{head}\n        Mutex [LIVRE] -> {t.name} adquire o Mutex [BLOQUEADO].", t)
            return False
        owner = m.owner
        m.contentions += 1
        self.stats["mutex_waits"] += 1
        m.waiters.append((t, c))
        t.waiting_mutex = m
        t.block_reason = f"Mutex '{m.name}'"
        self._emit(now, "mutex_wait", f"{head}\n        Mutex [BLOQUEADO por {owner.name}"
                                      f"{'' if owner.proc is t.proc else ' do PID ' + str(owner.proc.pid)}]!\n"
                                      f"        - Mudança de Estado de {t.name}: EXECUTANDO -> BLOQUEADO "
                                      "(Aguardando Mutex).", t)
        self._block(t, now, f"aguardando mutex '{m.name}'", f"Aguarda Mutex '{m.name}' -> Estado BLOQUEADO")
        cycle = find_cycle(t, m)
        if cycle:
            self._deadlock(cycle, now)
        return True

    def _deadlock(self, cycle: list, now: int) -> None:
        self.stats["deadlocks"] += 1
        parts = []
        for th in cycle:
            m = th.waiting_mutex
            parts.append(f"{th.label} espera '{m.name}' (dono: {m.owner.label})")
        victim = max(cycle, key=lambda th: (th.priority, th.proc.pid))
        self._emit(now, "deadlock", f"[t={now}ms] [DEADLOCK DETECTADO] ciclo no grafo de espera: " + " -> ".join(parts)
                   + f"\n        - Recuperação: encerrar '{victim.proc.name}' (PID {victim.proc.pid}, menor prioridade) "
                     "e liberar seus mutexes.", victim)
        self.abort(victim.proc, "deadlock (vítima escolhida para quebrar o ciclo)")

    def _release(self, t, m: Mutex, now: int) -> None:
        if m in t.held:
            t.held.remove(m)
        for c in t.criticals:
            if c.mutex == m.name and c.acquired:
                c.released = True
        if m.waiters:
            nxt, nc = m.waiters.popleft()
            m.owner = nxt
            m.acquisitions += 1
            nc.acquired = True
            nxt.held.append(m)
            nxt.waiting_mutex = None
            nxt.block_reason = ""
            self._enqueue(nxt, now, f"recebeu o mutex '{m.name}'")
            self._emit(now, "mutex_grant", f"[t={now}ms] {t.name} ({t.label}) libera o Mutex '{m.name}' -> entregue a "
                                           f"{nxt.name} ({nxt.label}): BLOQUEADO -> PRONTO", nxt)
        else:
            m.owner = None
            self._emit(now, "mutex_release", f"[t={now}ms] {t.name} ({t.label}) libera o Mutex '{m.name}' -> [LIVRE]", t)

    # ================================================================ passo
    def step(self) -> StepInfo | None:
        now = self.clock.now
        self._ev = []
        if self.stats["start"] is None:
            self.stats["start"] = now
        self._admit_and_wake(now)
        self._age(now)
        cur = self.running
        if cur is not None and self.preemptive and self.ready:
            best = min(self.ready, key=self._key)
            if self._better(best, cur):
                self.stats["preemptions"] += 1
                self._close(now, f"Preemptado por {best.label} (prioridade {best.effective_priority})")
                self.running = None
                cur.boost = 0
                self._enqueue(cur, now, "preemptado")
                self._emit(now, "preempt", f"[t={now}ms] Preempção: {best.label} (prioridade "
                                           f"{best.effective_priority}) tira {cur.label} da CPU", cur)
        while True:
            if self.running is None and self.ready:
                self._dispatch(now)
            if self.running is None:
                break
            if not self._boundary(self.running, now):
                break
        t = self.running
        self._account(t)
        if t is None:
            if not self.pending():
                self._close(now, "")
                return None
            if self._seg is None:
                self._open(now, None)
            self.clock.tick()
            self.stats["idle"] += 1
            self._admit_and_wake(self.clock.now)
            return StepInfo(now, self.clock.now, None, self._ev)
        info = self.executor(t) if self.executor else self.clock.tick()
        end = self.clock.now
        self.stats["busy"] += 1
        if t.finished:  # encerrado durante a instrução (SIGSEGV, OOM)
            self._admit_and_wake(end)
            return StepInfo(now, end, t, self._ev, info)
        t.cpu += 1
        t.quantum_left -= 1
        for c in t.criticals:
            if c.acquired and not c.released and t.cpu >= c.at + c.length:
                m = self.mutexes.get(c.mutex)
                if m is not None and m.owner is t:
                    self._release(t, m, end)
        if t.cpu >= t.burst:
            for m in list(t.held):
                self._release(t, m, end)
            t.completion = end
            self.running = None
            self._set(t, DONE, end, "burst concluído")
            level_empty = self.uses_priority and not any(r.effective_priority == t.effective_priority
                                                         for r in self.ready)
            self._close(end, f"{t.label} CONCLUÍDO!" + (f" (Fila P{t.priority} VAZIA)" if level_empty else ""))
            if all(x.finished for x in t.proc.threads) and self.on_exit:
                self.on_exit(t.proc)
            self._admit_and_wake(end)
        else:
            self._admit_and_wake(end)
            # A próxima instrução é uma syscall / pedido de mutex? Detectado já ao fim desta (como no Ex. 5.3).
            if self._boundary(t, end):
                return StepInfo(now, end, t, self._ev, info)
            if self.uses_quantum and t.quantum_left <= 0:
                self.stats["quantum_expirations"] += 1
                level = t.effective_priority if self.uses_priority else None
                self._close(end, f"Quantum {self.quantum}ms expirou -> Volta p/ "
                                 + (f"Fila P{level}" if level is not None else "fim da fila"))
                self.running = None
                t.boost = 0
                self._enqueue(t, end, "quantum expirou")
        return StepInfo(now, end, t, self._ev, info)

    def _account(self, running) -> None:
        for r in self.ready:
            r.wait += 1
        for b in self.threads:
            if b.state == BLOCKED:
                if b.waiting_mutex is not None:
                    b.blocked_mutex += 1
                else:
                    b.blocked_io += 1

    def stats_since(self, before: dict) -> dict:
        return {k: (v - (before.get(k) or 0) if isinstance(v, int) else v) for k, v in self.stats.items()}

    def run(self, max_steps: int | None = None) -> list[StepInfo]:
        out = []
        limit = max_steps if max_steps is not None else MAX_STEPS
        while len(out) < limit:
            s = self.step()
            if s is None:
                break
            out.append(s)
        return out

    def open_segment(self) -> Segment | None:
        return self._seg

    # ================================================================ métricas
    def metrics(self, threads: list | None = None) -> list[ThreadMetrics]:
        out = []
        now = self.clock.now
        for t in threads if threads is not None else self.threads:
            end = t.completion if t.completion is not None else now
            out.append(ThreadMetrics(t, t.arrival, t.burst, t.completion, t.time_in(READY, end),
                                     None if t.first_run is None else t.first_run - t.arrival,
                                     t.time_in(BLOCKED, end), t.faults, t.state == ABORTED))
        return out

    def summary(self, rows: list[ThreadMetrics], stats: dict | None = None) -> dict:
        done = [r for r in rows if r.completion is not None and not r.aborted]
        n = len(done)
        stats = stats or self.stats
        busy, idle = stats["busy"], stats["idle"]
        span = (max(r.completion for r in done) - min(r.arrival for r in done)) if done else 0
        return {
            "completed": n,
            "processes": len({id(r.thread.proc) for r in done if all(x.state == DONE for x in r.thread.proc.threads)}),
            "awt": sum(r.wait for r in done) / n if n else 0.0,
            "att": sum(r.turnaround for r in done) / n if n else 0.0,
            "art": sum(r.response for r in done if r.response is not None) / n if n else 0.0,
            "util": 100.0 * busy / (busy + idle) if busy + idle else 0.0,
            "busy": busy, "idle": idle, "span": span,
            "throughput": n / span if span else 0.0,
        }


def priority_text(p: int) -> str:
    return f"Prioridade {p} ({priority_label(p)})"
