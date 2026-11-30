"""Exibição de processos e do escalonador (formatos dos Exemplos 5.1 a 5.4 do enunciado)."""

from rich import box
from rich.console import Group
from rich.table import Table
from rich.text import Text

from ..fs.units import fmt_size, plural
from ..mem.render import color_of, fmt_kb, fmt_mb
from .scheduler import ALGORITHMS, Scheduler
from .thread import ABORTED, BLOCKED, DONE, NEW, READY, RUNNING, priority_label

STATE_STYLE = {NEW: "cyan", READY: "green", RUNNING: "bold yellow", BLOCKED: "bold red", DONE: "grey62",
               ABORTED: "red"}
EVENT_STYLE = {"syscall": "bold yellow", "syscall_denied": "bold red", "io_done": "green", "mutex_acquire": "cyan",
               "mutex_wait": "bold red", "mutex_grant": "green", "mutex_release": "cyan", "deadlock": "bold red",
               "abort": "bold red", "aging": "magenta", "preempt": "yellow", "dispatch": "grey50", "admit": "cyan",
               "random": "yellow"}
TIMELINE_EVENTS = {"io_done", "admit", "mutex_acquire", "mutex_wait", "mutex_grant", "mutex_release", "deadlock",
                   "abort", "aging", "syscall_denied"}


def _prio(p: int) -> str:
    return f"{p} ({priority_label(p)})"


# ===================================================================== criação
def render_created(proc, kernel) -> Group:
    t0 = proc.threads[0]
    mm = kernel.memory
    lines = [Text(f"[CRIAÇÃO DE PROCESSO] PID: {proc.pid} | Nome: {proc.name} | Prioridade: {_prio(proc.priority)}",
                  style="bold")]
    if proc.region is not None:
        r = proc.region
        lines.append(Text(f"Alocação     : Área Reservada contígua [{fmt_mb(r.start)} até {fmt_mb(r.end)}] "
                          f"({fmt_kb(r.size)}, base/limite, sem paginação)"))
    else:
        sp = proc.space
        lines.append(Text("Alocação     : Memória Virtual Paginada (Tabela de Páginas criada)"))
        lines.append(Text(f"               {plural(len(sp.pages), 'página')} de {fmt_size(mm.page_size)}, nenhuma "
                          f"moldura alocada (demanda) | fragmentação interna {sp.internal_fragmentation} B",
                          style="dim"))
    lines.append(Text(f"CPU          : burst de {proc.burst}ms por thread | {plural(len(proc.threads), 'thread')}"
                      f" | chegada em t={t0.arrival}ms"))
    calls = [s for s in t0.syscalls]
    if not calls and not t0.random_io:
        lines.append(Text("Syscall/I/O  : nenhuma (processo limitado por CPU)"))
    for sc in calls:
        where = f" sobre '{sc.file}'" if sc.file else ""
        lines.append(Text(f"Syscall/I/O  : {sc.kind}{where} agendada para t={sc.at}ms (Duração do Bloqueio: "
                          f"{sc.duration}ms)"))
    if t0.random_io:
        lines.append(Text(f"Syscall/I/O  : Evento Aleatório Habilitado (chance de {100 * t0.random_io.probability:.0f}% "
                          f"por instrução, até {t0.random_io.max_events} eventos)"))
    for c in t0.criticals:
        lines.append(Text(f"Região crít. : mutex '{c.mutex}' de t={c.at}ms a t={c.at + c.length}ms de CPU"
                          + (" (em cada thread)" if len(proc.threads) > 1 else "")))
    lines.append(Text(""))
    t = Text("Estado Inicial: ")
    t.append(proc.state, style=STATE_STYLE.get(proc.state, ""))
    t.append("  (NOVO -> PRONTO: admitido na fila de prioridade "
             f"{proc.priority})" if proc.state == READY else f"  (chega em t={t0.arrival}ms)", style="dim")
    lines.append(t)
    return Group(*lines)


# ===================================================================== passos (run_simulation)
def _counter(policy_key: str, entry, page, now) -> str:
    if policy_key == "lru":
        return f"Histórico LRU: Pág {page:02d} atualizada (t={now}ms)"
    if policy_key == "clock":
        return f"Segunda Chance: bit R da Pág {page:02d} = 1"
    loaded = entry.loaded_at if entry is not None and entry.loaded_at is not None else now
    return f"Fila FIFO: Pág {page:02d} na RAM desde t={loaded}ms"


def memory_lines(info, kernel) -> list[Text]:
    """A referência à memória feita pela instrução (HIT / PAGE FAULT / substituição)."""
    if not info:
        return []
    r, page = info.get("result"), info.get("page")
    if r is None:
        return [Text(f"CPU acessa: Página Lógica {page:02d} -> [FALHA] {info.get('error')}", style="bold red")]
    mm = kernel.memory
    if r.violation:
        return [Text(f"CPU acessa: endereço 0x{r.vaddr:X} -> [TRAP] {r.violation}", style="bold red")]
    if page is None:
        return [Text(f"CPU acessa: deslocamento 0x{r.vaddr:X} -> físico 0x{r.paddr:06X} (área reservada, "
                     "base + deslocamento, sem paginação)")]
    entry = r.proc.space.pages[page] if r.proc.space else None
    counter = _counter(mm.policy.key, entry, page, r.t)
    op = {"r": "lê", "w": "grava", "x": "busca instrução na"}.get(r.op, "acessa")
    if r.hit:
        t = Text(f"CPU {op}: Página Lógica {page:02d} -> ")
        t.append(f"[RAM: Moldura {r.frame:02d} - HIT]", style="green")
        t.append(f" | {counter}", style="dim")
        return [t]
    lines = [Text(f"CPU {op}: Página Lógica {page:02d} -> ") + Text("[PAGE FAULT!]", style="bold red")]
    policy = {"lru": "LRU", "fifo": "FIFO", "clock": "Segunda Chance"}[mm.policy.key]
    if r.victim:
        vproc, vpage, vframe, action = r.victim
        age = f" (não usada há {r.victim_age}ms)" if r.victim_age is not None else ""
        dest = "removida para o Swap" if action == "swap" else "descartada (limpa, sem E/S)"
        lines.append(Text(f"Substituição {policy}: Página Lógica {vpage:02d} do PID {vproc.pid}{age} {dest}.",
                          style="yellow"))
    source = {"swap": " (trazida do swap)", "arquivo": " (lida do executável)",
              "zero-fill": " (página nova: zerada)"}.get(r.source, "")
    lines.append(Text(f"Página Lógica {page:02d} alocada na Moldura {r.frame:02d}{source}. | {counter}", style="green"))
    return lines


def render_step(n: int, step, segments, kernel) -> Group:
    parts = []
    for e in step.events:
        if e.t == step.start and e.kind != "dispatch":
            parts.append(Text(e.text, style=EVENT_STYLE.get(e.kind, "")))
    if step.thread is None:
        parts.append(Text(f"--- STEP {n} (t={step.end}ms) | CPU OCIOSA (nenhuma thread pronta) ---", style="grey62"))
    else:
        t = step.thread
        who = f"PID {t.proc.pid}" + (f" / {t.name}" if len(t.proc.threads) > 1 else "")
        parts.append(Text(f"--- STEP {n} (t={step.end}ms) | Executando {who} ({t.proc.name}) ---", style="bold"))
        parts += memory_lines(step.info, kernel)
    for e in step.events:
        if e.t != step.start and e.kind != "dispatch":
            parts.append(Text(e.text, style=EVENT_STYLE.get(e.kind, "")))
    for sg in segments:
        if sg.thread is not None and sg.end == step.end and sg.reason:
            parts.append(Text(f"-> {sg.reason}", style="cyan"))
    return Group(*parts)


def render_frame_summary(steps, kernel) -> Group:
    """Exemplo 5.2: molduras usadas nestes passos (estado do acesso e último uso)."""
    mm = kernel.memory
    touched: dict[int, tuple] = {}
    for s in steps:
        r = (s.info or {}).get("result") if s.info else None
        if r is None or r.frame is None or r.page is None:
            continue
        touched[r.frame] = (r.proc.pid, r.page, "HIT" if r.hit else "PAGE FAULT (NEW)", r.t)
    table = Table(box=box.ASCII, title="[RESUMO DA GERÊNCIA DE MEMÓRIA (RAM DINÂMICA)]", title_justify="left",
                  title_style="bold")
    for col in ("Moldura RAM (F)", "Processo/Pág", "Estado de Acesso", "Último Acesso"):
        table.add_column(col, justify="center")
    for frame in sorted(touched, key=lambda f: touched[f][3]):
        pid, page, state, t = touched[frame]
        slot = mm.frames[frame]
        if slot is None or slot.proc.pid != pid or slot.entry.page != page:
            state = "substituída depois"
        table.add_row(f"Moldura {frame:02d}", f"PID {pid} / P{page}",
                      Text(state, style="green" if state == "HIT" else "yellow"), f"t = {t} ms")
    used = mm.n_frames - mm.free_frames
    return Group(table, Text(f"Ocupação da RAM dinâmica: {used}/{mm.n_frames} molduras | substituição "
                             f"{mm.policy.label} | relógio t={kernel.clock.now}ms", style="dim"))


# ===================================================================== filas e linha do tempo
def _tlist(threads, show_left: bool = True) -> str:
    items = []
    for t in threads:
        left = f", restam {t.remaining}ms" if show_left and t.cpu else ""
        items.append(f"{t.label} (Burst {t.burst}ms{left})")
    return "[" + ", ".join(items) + "]"


def render_queues(sched: Scheduler, title: str = "Fila de Pronto Inicial:") -> Group:
    lines = [Text(title, style="bold")]
    queues = sched.queues()
    if not queues:
        lines.append(Text("- (vazia)", style="dim"))
    for level, threads in queues.items():
        if sched.uses_priority:
            label = f"- Prioridade {level} ({priority_label(level)})"
            lines.append(Text(f"{label:<26}: {_tlist(threads)}"))
        else:
            lines.append(Text(f"- Fila única ({ALGORITHMS[sched.algorithm][0]}): {_tlist(threads)}"))
    if sched.running is not None:
        lines.append(Text(f"- Em execução             : {sched.running.label} (restam {sched.running.remaining}ms)",
                          style="yellow"))
    blocked = [t for t in sched.threads if t.state == BLOCKED]
    if blocked:
        lines.append(Text("- Bloqueados               : " + ", ".join(
            f"{t.label} ({t.block_reason}" + (f" até t={t.blocked_until}ms)" if t.blocked_until else ")")
            for t in blocked), style="red"))
    new = [t for t in sched.threads if t.state == NEW]
    if new:
        lines.append(Text("- Ainda não chegaram       : " + ", ".join(f"{t.label} (t={t.arrival}ms)" for t in new),
                          style="cyan"))
    return Group(*lines)


def render_timeline(sched: Scheduler, segments, events) -> Group:
    items = []
    for sg in segments:
        items.append((sg.start, 1, sg))
    for e in events:
        if e.kind in TIMELINE_EVENTS:
            items.append((e.t, 0, e))
    open_seg = sched.open_segment()
    lines = [Text("--- LINHA DO TEMPO DA CPU ---", style="bold")]
    for _, _, item in sorted(items, key=lambda x: (x[0], x[1])):
        if hasattr(item, "kind"):
            for i, ln in enumerate(item.text.split("\n")):
                lines.append(Text(ln if i == 0 else "      " + ln.strip(), style=EVENT_STYLE.get(item.kind, "")))
            continue
        lines.append(_segment_line(item.start, item.end, item.thread, item.reason))
    if open_seg is not None and open_seg.thread is not None and sched.clock.now > open_seg.start:
        lines.append(_segment_line(open_seg.start, sched.clock.now, open_seg.thread, "(continua em execução)"))
    return Group(*lines)


def _segment_line(start, end, thread, reason) -> Text:
    rng = f"[{start}ms - {end}ms]"
    t = Text(f"{rng:<13} ")
    if thread is None:
        t.append("CPU ociosa (todas as threads bloqueadas ou sem chegar)", style="grey50")
        return t
    t.append(f"Executando {thread.label}", style=f"bold {color_of(thread.proc.pid)}")
    if reason:
        t.append(f" | {reason}", style="bold green" if "CONCLUÍDO" in reason else
                 ("red" if "Encerrado" in reason or "BLOQUEADO" in reason else ""))
    return t


def render_gantt(sched: Scheduler, segments) -> Group:
    if not segments:
        return Group()
    start, end = segments[0].start, segments[-1].end
    span = end - start
    scale = max(1, -(-span // 64))
    symbols, legend = {}, []
    for sg in segments:
        if sg.thread is not None and id(sg.thread) not in symbols:
            sym = chr(ord("A") + len(symbols)) if len(symbols) < 26 else "?"
            symbols[id(sg.thread)] = (sym, sg.thread)
            legend.append((sym, sg.thread))
    bar = Text("  |")
    for tick in range(start, end, scale):
        owner = next((sg for sg in segments if sg.start <= tick < sg.end), None)
        if owner is None or owner.thread is None:
            bar.append("·", style="grey42")
        else:
            sym, th = symbols[id(owner.thread)]
            bar.append(sym, style=f"bold {color_of(th.proc.pid)}")
    bar.append("|")
    scale_line = Text("   " + "".join(str(((start + i * scale) // 10) % 10) if (start + i * scale) % 10 == 0 else " "
                                       for i in range(-(-span // scale))), style="grey42")
    leg = Text("  " + "  ".join(f"{s}={th.label}" for s, th in legend) + "  ·=ociosa"
               + (f"  (1 car. = {scale} ms)" if scale > 1 else "  (1 car. = 1 ms; dígitos = dezenas)"),
               style="grey50")
    return Group(Text("Diagrama de Gantt:", style="bold"), bar, scale_line, leg)


# ===================================================================== métricas
def render_metrics(sched: Scheduler, rows, title: str = "MÉTRICAS FINAIS DO ESCALONADOR",
                   stats: dict | None = None) -> Group:
    parts = [Text(f"================ {title} ================", style="bold")]
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False, collapse_padding=True,
                  caption="tempos em ms | WT = Tempo de Espera | TAT = Turnaround | PF = page faults",
                  caption_justify="left")
    for col in ("Processo", "Prio", "Chegada", "Burst", "Fim", "WT", "TAT", "Resposta", "Bloq.", "PF"):
        table.add_column(col, justify="left" if col == "Processo" else "right", no_wrap=True)
    for m in rows:
        t = m.thread
        if m.aborted:
            fin = Text("abortado", style="red")
        else:
            fin = str(m.completion) if m.completion is not None else Text(t.state, style=STATE_STYLE.get(t.state))
        tat = str(m.turnaround) if m.turnaround is not None and not m.aborted else "—"
        table.add_row(Text(f"{t.label}", style=color_of(t.proc.pid)), str(t.priority), str(m.arrival), str(m.burst),
                      fin, str(m.wait), tat, str(m.response) if m.response is not None else "—", str(m.blocked),
                      str(m.faults))
    parts.append(table)
    st = stats or sched.stats
    s = sched.summary(rows, st)
    threads = [m.thread for m in rows]
    parts += [
        Text(f"* Tempo Médio de Espera (AWT)  : {s['awt']:.2f} ms", style="bold"),
        Text(f"* Tempo Médio de Retorno (ATT) : {s['att']:.2f} ms", style="bold"),
        Text(f"* Tempo Médio de Resposta      : {s['art']:.2f} ms"),
        Text(f"* Trocas de Contexto Totais    : {st['switches']} trocas ({st['process_switches']} entre processos, "
             f"{st['thread_switches']} entre threads do mesmo processo)", style="bold"),
        Text(f"* Utilização Global da CPU     : {s['util']:.0f}% ({s['busy']} ms ocupada, {s['idle']} ms ociosa "
             "nos passos do escalonador)", style="bold"),
        Text(f"* Vazão (throughput)           : {plural(s['processes'], 'processo')} ({plural(s['completed'], 'thread')})"
             f" em {s['span']} ms" + (f" = {1000 * s['processes'] / s['span']:.0f} processos/s" if s['span'] else "")),
        Text(f"* Preempções: {st['preemptions']} | quantum expirado: {st['quantum_expirations']} | syscalls de E/S: "
             f"{sum(t.io_calls for t in threads)} | esperas por mutex: {st['mutex_waits']} | deadlocks: "
             f"{st['deadlocks']} | page faults: {sum(m.faults for m in rows)}"),
        Text("WT = tempo na fila de pronto = TAT − burst − tempo bloqueado | Resposta = 1º despacho − chegada",
             style="grey42"),
        Text("=" * 72, style="bold"),
    ]
    return Group(*parts)


def render_compare(results: list[tuple[str, dict, dict]], current: str) -> Table:
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False, title="[COMPARAÇÃO DE ALGORITMOS] mesmo perfil de carga "
                  "(CPU, syscalls e mutex; sem simulação de memória)", title_justify="left", title_style="bold")
    for col in ("algoritmo", "AWT", "ATT", "resposta", "trocas", "fim"):
        table.add_column(col, justify="left" if col == "algoritmo" else "right", no_wrap=True)
    best = min(r[1]["awt"] for r in results)
    for key, s, st in results:
        style = "bold green" if s["awt"] == best else ""
        name = ALGORITHMS[key][0] + (" *" if key == current else "")
        table.add_row(Text(name, style=style), f"{s['awt']:.2f} ms", f"{s['att']:.2f} ms", f"{s['art']:.2f} ms",
                      str(st["switches"]), f"t={s['end']}ms")
    table.caption = "* = algoritmo atual | verde = menor tempo médio de espera"
    table.caption_justify = "left"
    return table


# ===================================================================== estado
def render_status(kernel) -> Group:
    sched = kernel.scheduler
    parts = [Text(f"[ESCALONADOR] {sched.describe()} | relógio t={kernel.clock.now}ms", style="bold"),
             render_queues(sched, "Filas:")]
    procs = [p for p in kernel.procs if p.threads]
    if procs:
        table = Table(box=box.SIMPLE_HEAD, pad_edge=False, collapse_padding=True)
        for col in ("PID", "processo", "thread", "estado", "prio", "CPU", "detalhe"):
            table.add_column(col, no_wrap=True, justify="right" if col in ("PID", "prio", "CPU") else "left")
        for p in procs:
            for t in p.threads:
                detail = t.block_reason if t.state == BLOCKED else (t.end_reason if t.state == ABORTED else "")
                if t.state == BLOCKED and t.blocked_until is not None:
                    detail += f" até t={t.blocked_until}ms"
                if t.held:
                    detail += (" | " if detail else "") + "segura " + ", ".join(f"'{m.name}'" for m in t.held)
                table.add_row(str(p.pid), Text(p.name, style=color_of(p.pid)), t.name,
                              Text(t.state, style=STATE_STYLE.get(t.state, "")), str(t.effective_priority),
                              f"{t.cpu}/{t.burst}", detail)
        parts.append(table)
    if sched.mutexes:
        parts.append(render_mutexes(sched))
    return Group(*parts)


def render_mutexes(sched: Scheduler) -> Table:
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False, collapse_padding=True, title="Mutexes", title_justify="left",
                  title_style="bold")
    for col in ("mutex", "estado", "dono", "fila de espera", "aquisições", "disputas"):
        table.add_column(col, no_wrap=True, justify="right" if col in ("aquisições", "disputas") else "left")
    for m in sched.mutexes.values():
        table.add_row(m.name, Text("BLOQUEADO" if m.locked else "LIVRE", style="red" if m.locked else "green"),
                      m.owner.label if m.owner else "—", ", ".join(w.label for w, _ in m.waiters) or "—",
                      str(m.acquisitions), str(m.contentions))
    return table


def render_proc_info(proc, now: int) -> Group:
    parts = [Text(f"[PROCESSO] {proc.label} | dono {proc.user} | {proc.kind} | prioridade {_prio(proc.priority)} | "
                  f"estado {proc.state}", style="bold")]
    for t in proc.threads:
        end = t.completion if t.completion is not None else now
        parts.append(Text(f"Thread {t.name}: CPU {t.cpu}/{t.burst} ms | na fila de pronto {t.time_in(READY, end)} ms | "
                          f"bloqueada {t.time_in(BLOCKED, end)} ms ({t.blocked_io} de E/S, {t.blocked_mutex} de mutex) "
                          f"| page faults {t.faults}", style="cyan"))
        for when, old, new, why in t.history:
            line = Text(f"  t={when:>4}ms  ")
            line.append(old, style=STATE_STYLE.get(old, ""))
            line.append(" -> ")
            line.append(new, style=STATE_STYLE.get(new, ""))
            if why:
                line.append(f"  ({why})", style="dim")
            parts.append(line)
    return Group(*parts)
