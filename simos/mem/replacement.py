"""Algoritmos de substituição de páginas.

As políticas trabalham sobre o vetor de molduras: cada moldura ocupada tem uma
`entry` (com loaded_at, last_access e o bit referenced) e um `label` legível.
A mesma implementação atende a gerência de memória real (processos do shell) e o
simulador de cadeias de referência (page_simulate), que acrescenta o Ótimo (OPT).

  FIFO            expulsa a página que está há mais tempo na RAM
  LRU             expulsa a página usada há mais tempo (menos recentemente usada)
  Segunda Chance  FIFO circular (relógio): página com R=1 ganha outra chance
                  (R←0, o ponteiro avança); a primeira com R=0 sai
  Ótimo (OPT)     expulsa a página que demorará mais a ser usada (só no simulador,
                  pois exige conhecer o futuro); é o limite inferior de faltas
"""

from dataclasses import dataclass, field

POLICIES = {"fifo": "FIFO", "lru": "LRU", "clock": "Segunda Chance (relógio)"}
SIM_POLICIES = {**POLICIES, "opt": "Ótimo (OPT)"}
ALIASES = {
    "fifo": "fifo", "lru": "lru",
    "clock": "clock", "relogio": "clock", "relógio": "clock", "segunda-chance": "clock",
    "segunda_chance": "clock", "second-chance": "clock", "sc": "clock",
    "opt": "opt", "otimo": "opt", "ótimo": "opt", "optimal": "opt",
}
MAX_TRACE = 8  # passos do relógio exibidos antes de resumir


def normalize(name: str, simulator: bool = False) -> str:
    key = ALIASES.get(name.lower())
    allowed = SIM_POLICIES if simulator else POLICIES
    if key not in allowed:
        raise ValueError(f"algoritmo desconhecido: '{name}' (use {', '.join(allowed)})")
    return key


class Policy:
    key = ""

    @property
    def label(self) -> str:
        return POLICIES[self.key]

    def victim(self, frames: list, candidates: list[int], now: int) -> tuple[int, list[str]]:
        raise NotImplementedError

    def reset(self) -> None:
        pass


class FIFOPolicy(Policy):
    key = "fifo"

    def victim(self, frames, candidates, now):
        f = min(candidates, key=lambda i: (frames[i].entry.loaded_at, i))
        e = frames[f].entry
        return f, [f"Fila FIFO: {frames[f].label} está na RAM desde t={e.loaded_at} ms "
                   f"(há {now - e.loaded_at} ms) — a primeira que entrou é a primeira a sair."]


class LRUPolicy(Policy):
    key = "lru"

    def victim(self, frames, candidates, now):
        order = sorted(candidates, key=lambda i: (frames[i].entry.last_access, i))
        f = order[0]
        e = frames[f].entry
        steps = [f"Analisando histórico de acesso: {frames[f].label} não é usada há "
                 f"{now - e.last_access}ms (Mais antiga)."]
        if len(order) > 1:
            others = ", ".join(f"{frames[i].label} ({now - frames[i].entry.last_access} ms)" for i in order[1:3])
            steps.append(f"  próximas na ordem LRU: {others}")
        return f, steps


class ClockPolicy(Policy):
    """Segunda Chance com ponteiro circular sobre as molduras (algoritmo do relógio)."""

    key = "clock"

    def __init__(self):
        self.hand = 0

    def reset(self) -> None:
        self.hand = 0

    def victim(self, frames, candidates, now):
        allowed = set(candidates)
        steps: list[str] = []
        chances = 0
        n = len(frames)
        for _ in range(2 * n + 1):  # na 2ª volta todos já estão com R=0
            f = self.hand
            self.hand = (self.hand + 1) % n
            if f not in allowed:
                continue
            e = frames[f].entry
            if e.referenced:
                e.referenced = False
                chances += 1
                if chances <= MAX_TRACE:
                    steps.append(f"Ponteiro na Moldura {f}: {frames[f].label} tem R=1 → segunda chance (R←0)")
                continue
            if chances > MAX_TRACE:
                steps.append(f"... (+{chances - MAX_TRACE} segundas chances)")
            steps.append(f"Ponteiro na Moldura {f}: {frames[f].label} tem R=0 → escolhida como vítima")
            return f, steps
        raise AssertionError("o relógio sempre encontra uma vítima")


def make_policy(key: str) -> Policy:
    return {"fifo": FIFOPolicy, "lru": LRUPolicy, "clock": ClockPolicy}[normalize(key)]()


# ===================================================================== simulador
@dataclass
class _SimEntry:
    page: int
    loaded_at: int
    last_access: int
    referenced: bool = True


@dataclass
class _SimSlot:
    entry: _SimEntry

    @property
    def label(self) -> str:
        return f"página {self.entry.page}"


@dataclass
class SimResult:
    algorithm: str
    frames: int
    refs: list[int]
    snapshots: list[list[int | None]] = field(default_factory=list)  # molduras após cada referência
    faults: list[bool] = field(default_factory=list)
    victims: list[int | None] = field(default_factory=list)

    @property
    def total_faults(self) -> int:
        return sum(self.faults)

    @property
    def label(self) -> str:
        return SIM_POLICIES[self.algorithm]

    @property
    def fault_rate(self) -> float:
        return 100.0 * self.total_faults / len(self.refs) if self.refs else 0.0


def simulate(algorithm: str, refs: list[int], n_frames: int) -> SimResult:
    """Executa a cadeia de referências com n molduras (todas começam vazias)."""
    algorithm = normalize(algorithm, simulator=True)
    policy = None if algorithm == "opt" else make_policy(algorithm)
    frames: list[_SimSlot | None] = [None] * n_frames
    result = SimResult(algorithm, n_frames, list(refs))
    for t, page in enumerate(refs):
        where = next((i for i, s in enumerate(frames) if s is not None and s.entry.page == page), None)
        victim = None
        if where is not None:
            e = frames[where].entry
            e.last_access, e.referenced = t, True
            result.faults.append(False)
        else:
            result.faults.append(True)
            free = next((i for i, s in enumerate(frames) if s is None), None)
            if free is None:
                occupied = list(range(n_frames))
                if policy is None:
                    free = _optimal_victim(frames, refs, t)
                else:
                    free, _ = policy.victim(frames, occupied, t)
                victim = frames[free].entry.page
            frames[free] = _SimSlot(_SimEntry(page, t, t))
        result.victims.append(victim)
        result.snapshots.append([s.entry.page if s else None for s in frames])
    return result


def _optimal_victim(frames: list[_SimSlot], refs: list[int], t: int) -> int:
    def next_use(i: int) -> int:
        page = frames[i].entry.page
        for j in range(t + 1, len(refs)):
            if refs[j] == page:
                return j
        return len(refs) + i  # nunca mais usada (desempate pela moldura)

    return max(range(len(frames)), key=next_use)
