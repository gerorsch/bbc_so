"""Threads (TCB), syscalls agendadas e regiões críticas.

Cada processo escalonável tem uma ou mais threads de kernel (modelo 1:1): a thread é
a unidade que o escalonador põe na CPU. As threads de um processo compartilham o
espaço de endereçamento (a tabela de páginas da Etapa 4).

Ciclo de vida:  NOVO → PRONTO → EXECUTANDO → BLOQUEADO → PRONTO ... → CONCLUÍDO

O "programa" de uma thread é descrito pelo perfil informado na criação:
  burst                tempo total de CPU (1 instrução = 1 ms = 1 referência à memória)
  syscalls agendadas   "read_disk at 3ms (duration: 4ms)": ao atingir 3 ms de CPU a
                       thread faz a chamada de sistema e fica BLOQUEADA por 4 ms
  syscall aleatória    "random": a cada instrução há uma chance de disparar E/S
  região crítica       "Buffer_Video at 1ms for 2ms": ao atingir 1 ms de CPU pede o
                       mutex; o libera depois de 2 ms de CPU dentro da região
"""

import random
import re
from dataclasses import dataclass, field

from .process import ProcessError

NEW, READY, RUNNING, BLOCKED, DONE = "NOVO", "PRONTO", "EXECUTANDO", "BLOQUEADO", "CONCLUÍDO"
ABORTED = "ENCERRADO"

SYSCALL_LABELS = {
    "read_disk": ("leitura de disco", "E/S de Disco"),
    "write_disk": ("escrita em disco", "E/S de Disco"),
    "net_recv": ("recepção de rede", "E/S de Rede"),
    "net_send": ("envio pela rede", "E/S de Rede"),
    "input": ("leitura do teclado", "Entrada do Usuário"),
    "sleep": ("espera temporizada (sleep)", "Temporizador"),
}
_SYSCALL_RE = re.compile(
    r"^(?P<kind>\w+)(?:\s+(?P<file>/\S+))?\s+at\s+(?P<at>\d+)\s*ms"
    r"(?:\s*\(\s*(?:duration|duração|duracao)\s*:?\s*(?P<dur>\d+)\s*ms\s*\))?$", re.IGNORECASE)
_RANDOM_RE = re.compile(r"^random(?:\s*\(\s*(?:p\s*=\s*)?(?P<p>0?\.\d+|1(?:\.0)?)\s*\))?$", re.IGNORECASE)
_CRIT_RE = re.compile(r"^(?P<name>[\w.-]+)\s+at\s+(?P<at>\d+)\s*ms\s+for\s+(?P<len>\d+)\s*ms$", re.IGNORECASE)
DEFAULT_IO_MS = 4
RANDOM_P, RANDOM_MAX, RANDOM_DUR = 0.15, 2, (2, 5)


@dataclass
class Syscall:
    kind: str
    at: int  # instante, em ms de CPU da thread
    duration: int
    file: str | None = None
    done: bool = False

    @property
    def verb(self) -> str:
        return SYSCALL_LABELS.get(self.kind, (self.kind, "E/S"))[0]

    @property
    def device(self) -> str:
        return SYSCALL_LABELS.get(self.kind, (self.kind, "E/S"))[1]


@dataclass
class RandomIO:
    probability: float = RANDOM_P
    max_events: int = RANDOM_MAX
    fired: int = 0


@dataclass
class CriticalSection:
    mutex: str
    at: int
    length: int
    acquired: bool = False
    released: bool = False


def parse_syscalls(text: str | None) -> tuple[list[Syscall], RandomIO | None]:
    """'read_disk at 3ms (duration: 4ms); sleep at 6ms (duration: 2ms)' ou 'random' / 'random(0.3)'."""
    calls, rand = [], None
    for part in (text or "").split(";"):
        part = part.strip()
        if not part:
            continue
        m = _RANDOM_RE.match(part)
        if m:
            rand = RandomIO(float(m.group("p")) if m.group("p") else RANDOM_P)
            continue
        m = _SYSCALL_RE.match(part)
        if not m:
            raise ProcessError(f"syscall inválida: '{part}' (ex.: \"read_disk at 3ms (duration: 4ms)\", "
                               "\"write_disk /tmp/log.txt at 2ms\" ou \"random\")")
        kind = m.group("kind").lower()
        if kind not in SYSCALL_LABELS:
            raise ProcessError(f"syscall desconhecida: '{kind}' (use {', '.join(SYSCALL_LABELS)})")
        if m.group("file") and kind not in ("read_disk", "write_disk"):
            raise ProcessError(f"só read_disk e write_disk aceitam um arquivo (em '{part}')")
        duration = int(m.group("dur")) if m.group("dur") else DEFAULT_IO_MS
        if duration <= 0:
            raise ProcessError("a duração do bloqueio deve ser maior que zero")
        calls.append(Syscall(kind, int(m.group("at")), duration, m.group("file")))
    return sorted(calls, key=lambda s: s.at), rand


def parse_criticals(text: str | None) -> list[CriticalSection]:
    """'Buffer_Video at 1ms for 2ms; Log at 4ms for 1ms' (os mutexes são globais, por nome)."""
    out = []
    for part in (text or "").split(";"):
        part = part.strip()
        if not part:
            continue
        m = _CRIT_RE.match(part)
        if not m:
            raise ProcessError(f"região crítica inválida: '{part}' (ex.: \"Buffer_Video at 1ms for 2ms\")")
        if int(m.group("len")) <= 0:
            raise ProcessError("a região crítica precisa durar ao menos 1 ms")
        out.append(CriticalSection(m.group("name"), int(m.group("at")), int(m.group("len"))))
    return sorted(out, key=lambda c: c.at)


def priority_label(p: int) -> str:
    return {0: "Crítica", 1: "Alta", 2: "Baixa", 3: "Muito baixa"}.get(p, "Mínima")


@dataclass
class Thread:
    proc: object  # Process
    tid: int
    burst: int
    priority: int
    arrival: int
    syscalls: list[Syscall] = field(default_factory=list)
    random_io: RandomIO | None = None
    criticals: list[CriticalSection] = field(default_factory=list)
    refs: list[int] | None = None  # cadeia de páginas (None = gerada com localidade)
    seed: int = 0  # semente dos sorteios (syscall aleatória, páginas): simulação reproduzível
    state: str = NEW
    cpu: int = 0
    seq: int = 0  # ordem na fila de pronto
    quantum_left: int = 0
    boost: int = 0  # envelhecimento (aging)
    ready_since: int = 0
    blocked_until: int | None = None
    block_reason: str = ""
    waiting_mutex: object | None = None
    held: list = field(default_factory=list)
    ref_index: int = 0
    last_page: int = 0
    # métricas
    first_run: int | None = None
    completion: int | None = None
    wait: int = 0
    blocked_io: int = 0
    blocked_mutex: int = 0
    faults: int = 0
    io_calls: int = 0
    end_reason: str = ""
    history: list = field(default_factory=list)  # (t, de, para, motivo)

    def __post_init__(self):
        # Fontes de sorteio separadas: a E/S aleatória sai igual com ou sem simulação de memória.
        self.rng_io = random.Random(self.seed)
        self.rng_mem = random.Random(self.seed + 1)
        self._spec = (list(self.syscalls), self.random_io, list(self.criticals))
        self._checked_cpu = -1

    def fresh(self, proc) -> "Thread":
        """Cópia no estado inicial (NOVO), para simular o mesmo perfil com outro algoritmo."""
        syscalls, rand, crits = self._spec
        return Thread(proc, self.tid, self.burst, self.priority, self.arrival,
                      [Syscall(s.kind, s.at, s.duration, s.file) for s in syscalls],
                      RandomIO(rand.probability, rand.max_events) if rand else None,
                      [CriticalSection(c.mutex, c.at, c.length) for c in crits], self.refs, self.seed)

    @property
    def label(self) -> str:
        if len(getattr(self.proc, "threads", [])) > 1:
            return f"PID {self.proc.pid}/T{self.tid}"
        return f"PID {self.proc.pid}"

    @property
    def name(self) -> str:
        return f"T{self.tid}"

    @property
    def effective_priority(self) -> int:
        return max(0, self.priority - self.boost)

    @property
    def remaining(self) -> int:
        return self.burst - self.cpu

    @property
    def finished(self) -> bool:
        return self.state in (DONE, ABORTED)

    def set_state(self, new: str, t: int, reason: str = "") -> None:
        if new != self.state:
            self.history.append((t, self.state, new, reason))
            self.state = new

    def time_in(self, state: str, now: int) -> int:
        """Tempo total passado em um estado, pelo histórico de transições (instantes do relógio)."""
        total, current, since = 0, NEW, self.arrival
        for when, _, new, _ in self.history:
            if current == state:
                total += when - since
            current, since = new, when
        if current == state:
            total += now - since
        return total

    def in_critical(self) -> bool:
        return any(c.acquired and not c.released for c in self.criticals)

    def next_page(self, n_pages: int) -> int:
        """Próxima página referenciada: a cadeia informada ou um modelo de localidade de referência."""
        if self.refs:
            page = self.refs[self.ref_index % len(self.refs)]
            self.ref_index += 1
        elif self.rng_mem.random() < 0.75:  # localidade: fica perto da última página
            page = min(n_pages - 1, max(0, self.last_page + self.rng_mem.choice((-1, 0, 0, 1))))
        else:
            page = self.rng_mem.randrange(n_pages)
        self.last_page = page
        return page
