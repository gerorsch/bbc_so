"""Área reservada da RAM: alocação contígua em partições variáveis (sem paginação).

Cada processo crítico recebe um único intervalo [início, fim) de endereços físicos e
é traduzido pelos registros base/limite: físico = base + deslocamento, com
deslocamento < limite. A liberação deixa lacunas entre os blocos ocupados — a
fragmentação externa —, que a compactação elimina deslizando os blocos para o
início da área (realocação: só o registro base muda).

Estratégias de escolha da lacuna: first-fit (primeira que cabe), best-fit (a menor
que cabe) e worst-fit (a maior).
"""

from dataclasses import dataclass

from ..fs.errors import FSError
from ..fs.units import fmt_size

KB = 1024
FITS = {"first": "first-fit", "best": "best-fit", "worst": "worst-fit"}
FIT_ALIASES = {"first": "first", "first-fit": "first", "primeiro": "first",
               "best": "best", "best-fit": "best", "melhor": "best",
               "worst": "worst", "worst-fit": "worst", "pior": "worst"}


def normalize_fit(name: str) -> str:
    key = FIT_ALIASES.get(name.lower())
    if key is None:
        raise ValueError(f"estratégia desconhecida: '{name}' (use first, best ou worst)")
    return key


class ContiguousAllocError(FSError):
    def __init__(self, message: str, fragmented: bool):
        super().__init__(message)
        self.fragmented = fragmented


@dataclass
class Region:
    start: int
    size: int
    pid: int
    name: str

    @property
    def end(self) -> int:
        return self.start + self.size


@dataclass
class Hole:
    start: int
    size: int

    @property
    def end(self) -> int:
        return self.start + self.size


@dataclass
class ExternalFragmentation:
    total: int
    used: int
    free: int
    largest: int
    holes: int

    @property
    def fragmented(self) -> bool:
        return self.holes > 1

    @property
    def percent(self) -> float:
        """1 − maior lacuna / espaço livre: 0% = todo o espaço livre está num bloco só."""
        return 0.0 if not self.free else 100.0 * (1 - self.largest / self.free)

    @property
    def failing_request(self) -> int | None:
        """Um pedido que caberia no total livre, mas não em nenhuma lacuna (para o diagnóstico)."""
        if not self.fragmented:
            return None
        size = self.largest + (self.free - self.largest) // 2
        size = -(-size // KB) * KB
        return min(max(size, self.largest + 1), self.free)


class ContiguousArea:
    def __init__(self, base: int, size: int):
        self.base = base
        self.size = size
        self.regions: list[Region] = []  # ordenadas pelo endereço de início

    @property
    def end(self) -> int:
        return self.base + self.size

    def holes(self) -> list[Hole]:
        holes, cursor = [], self.base
        for r in self.regions:
            if r.start > cursor:
                holes.append(Hole(cursor, r.start - cursor))
            cursor = r.end
        if cursor < self.end:
            holes.append(Hole(cursor, self.end - cursor))
        return holes

    def layout(self) -> list[Region | Hole]:
        """Regiões e lacunas em ordem de endereço (para o mapa)."""
        return sorted([*self.regions, *self.holes()], key=lambda x: x.start)

    def fragmentation(self) -> ExternalFragmentation:
        holes = self.holes()
        free = sum(h.size for h in holes)
        return ExternalFragmentation(self.size, self.size - free, free, max((h.size for h in holes), default=0),
                                     len(holes))

    def region_of(self, pid: int) -> Region | None:
        return next((r for r in self.regions if r.pid == pid), None)

    def choose(self, size: int, fit: str) -> Hole | None:
        fitting = [h for h in self.holes() if h.size >= size]
        if not fitting:
            return None
        if fit == "best":
            return min(fitting, key=lambda h: (h.size, h.start))
        if fit == "worst":
            return max(fitting, key=lambda h: (h.size, -h.start))
        return fitting[0]

    def allocate(self, size: int, pid: int, name: str, fit: str = "first", at: int | None = None) -> Region:
        if size <= 0:
            raise FSError("tamanho do processo deve ser maior que zero")
        if at is not None:
            hole = next((h for h in self.holes() if h.start <= at and at + size <= h.end), None)
            start = at if hole else None
        else:
            hole = self.choose(size, fit)
            start = hole.start if hole else None
        if start is None:
            frag = self.fragmentation()
            if size > frag.free:
                raise ContiguousAllocError(
                    f"área reservada sem espaço: pedido de {fmt_size(size)}, livres {fmt_size(frag.free)} "
                    f"de {fmt_size(self.size)}", fragmented=False)
            raise ContiguousAllocError(
                f"fragmentação externa: há {fmt_size(frag.free)} livres na área reservada, mas o maior bloco "
                f"contíguo tem {fmt_size(frag.largest)} ({frag.holes} fragmentos não contíguos). "
                "Execute 'memory_compact --reserved'", fragmented=True)
        region = Region(start, size, pid, name)
        self.regions.append(region)
        self.regions.sort(key=lambda r: r.start)
        return region

    def release(self, pid: int) -> Region:
        region = self.region_of(pid)
        if region is None:
            raise FSError(f"PID {pid} não tem região na área reservada")
        self.regions.remove(region)
        return region

    def compact(self, move) -> list[tuple[Region, int, int]]:
        """Desliza cada bloco ocupado para o início da área, na ordem atual.

        `move(origem, destino, tamanho)` copia o conteúdo na RAM. Devolve
        (região, início antigo, início novo) de cada bloco realocado.
        """
        moved, cursor = [], self.base
        for r in self.regions:
            if r.start != cursor:
                old = r.start
                move(old, cursor, r.size)
                r.start = cursor
                moved.append((r, old, cursor))
            cursor = r.end
        return moved
