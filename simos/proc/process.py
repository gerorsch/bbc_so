"""Bloco de controle de processo (PCB) e tabela de processos.

O PCB guarda a identificação, o dono (Etapa 3), o descritor de memória (Etapa 4:
região contígua na área reservada para os críticos, espaço paginado para os comuns)
e, para os processos escalonáveis (Etapa 5), o burst, a prioridade e as threads.
"""

from dataclasses import dataclass, field

from ..fs.errors import FSError

KERNEL, CRITICAL, NORMAL = "núcleo", "crítico", "normal"
KIND_ALIASES = {
    "critical": CRITICAL, "critico": CRITICAL, "crítico": CRITICAL, "kernel": CRITICAL,
    "normal": NORMAL, "user": NORMAL, "usuario": NORMAL, "usuário": NORMAL, "comum": NORMAL,
}
MAX_NAME = 32


class ProcessError(FSError):
    pass


@dataclass
class Process:
    pid: int
    name: str
    kind: str
    uid: int
    user: str
    size: int  # bytes pedidos pelo processo (imagem completa)
    created: int  # instante de criação (ms do relógio do sistema)
    program: str | None = None  # arquivo executável de origem, se houver
    state: str = "pronto"
    region: object | None = None  # Region (área reservada) — crítico/núcleo
    space: object | None = None  # AddressSpace (paginado) — normal
    stats: dict = field(default_factory=lambda: {"refs": 0, "faults": 0})
    # Escalonamento (Etapa 5): só processos criados com --burst entram na CPU
    burst: int | None = None
    priority: int | None = None
    threads: list = field(default_factory=list)

    @property
    def schedulable(self) -> bool:
        return self.burst is not None

    @property
    def finished(self) -> bool:
        return self.state in ("CONCLUÍDO", "ENCERRADO")

    @property
    def paged(self) -> bool:
        return self.space is not None

    @property
    def label(self) -> str:
        return f"'{self.name}' (PID {self.pid})"


class ProcessTable:
    FIRST_PID = 100

    def __init__(self):
        self.procs: dict[int, Process] = {}
        self.next_pid = self.FIRST_PID

    def __iter__(self):
        return iter(sorted(self.procs.values(), key=lambda p: p.pid))

    def __len__(self) -> int:
        return len(self.procs)

    def new(self, name: str, kind: str, uid: int, user: str, size: int, now: int,
            program: str | None = None, pid: int | None = None) -> Process:
        if not name or len(name) > MAX_NAME or any(c.isspace() for c in name):
            raise ProcessError(f"nome de processo inválido: '{name}' (sem espaços, até {MAX_NAME} caracteres)")
        for old in [p for p in self.procs.values() if p.name == name]:
            if not old.finished:
                raise ProcessError(f"já existe um processo chamado '{name}'")
            del self.procs[old.pid]  # o nome de um processo já concluído pode ser reutilizado
        if pid is None:
            pid, self.next_pid = self.next_pid, self.next_pid + 1
        proc = Process(pid, name, kind, uid, user, size, now, program)
        self.procs[pid] = proc
        return proc

    def get(self, ref: str) -> Process:
        """Busca por nome ou PID."""
        ref = str(ref).strip()
        if ref.isdigit() and int(ref) in self.procs:
            return self.procs[int(ref)]
        for p in self.procs.values():
            if p.name == ref:
                return p
        raise ProcessError(f"processo não encontrado: '{ref}' (veja 'ps')")

    def remove(self, pid: int) -> Process:
        return self.procs.pop(pid)
