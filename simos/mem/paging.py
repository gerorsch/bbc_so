"""Paginação: tabela de páginas de cada processo comum.

O endereço lógico é dividido em (página, deslocamento):

    página = endereço // tamanho_da_página      deslocamento = endereço % tamanho_da_página

e a entrada da tabela de páginas diz em que moldura física a página está (bit de
validade/presença). A tradução é: físico = base_da_RAM_dinâmica + moldura × tamanho + deslocamento.

Bits de cada entrada:
  V  presente na RAM           R  referenciada (usada pela Segunda Chance)
  M  modificada ("suja"): ao sair da RAM precisa ser gravada no swap
  prot  r/w/x por página: código do programa é r-x; dados e pilha são rw-

Origem do conteúdo quando a página ainda não está na RAM:
  arquivo   páginas de código: lidas do executável no sistema de arquivos
  anônima   dados: a 1ª falta preenche com zeros (demand-zero); depois de gravada
            e expulsa, a página passa a morar no swap
"""

from dataclasses import dataclass, field

ANON, FILE = "anônima", "arquivo"


@dataclass
class PageEntry:
    page: int
    used: int  # bytes do processo nesta página (o resto é fragmentação interna)
    prot: str = "rw-"
    backing: str = ANON
    file_offset: int = 0  # (FILE) deslocamento no executável
    file_bytes: int = 0  # (FILE) bytes do executável nesta página
    present: bool = False
    frame: int | None = None
    referenced: bool = False
    dirty: bool = False
    swap_slot: int | None = None  # página com cópia no swap
    loaded_at: int | None = None  # instante da carga (FIFO)
    last_access: int | None = None  # instante do último acesso (LRU)
    accesses: int = 0
    faults: int = 0

    @property
    def bits(self) -> str:
        return ("V" if self.present else "-") + ("R" if self.referenced else "-") + ("M" if self.dirty else "-")

    def can(self, op: str) -> bool:
        return {"r": "r", "w": "w", "x": "x"}[op] in self.prot


@dataclass
class AddressSpace:
    page_size: int
    pages: list[PageEntry]
    text_pages: int = 0  # páginas de código (vindas do executável)
    program_inode: int | None = None
    program_path: str | None = None
    stats: dict = field(default_factory=lambda: {"refs": 0, "faults": 0})

    @property
    def virtual_size(self) -> int:
        return len(self.pages) * self.page_size

    @property
    def used_bytes(self) -> int:
        return sum(p.used for p in self.pages)

    @property
    def internal_fragmentation(self) -> int:
        return sum(self.page_size - p.used for p in self.pages)

    def resident(self) -> list[PageEntry]:
        return [p for p in self.pages if p.present]

    def swapped(self) -> list[PageEntry]:
        return [p for p in self.pages if p.swap_slot is not None]

    def underused(self) -> list[PageEntry]:
        return [p for p in self.pages if p.used < self.page_size]

    def split(self, vaddr: int) -> tuple[int, int]:
        return vaddr // self.page_size, vaddr % self.page_size


def build_pages(page_size: int, data_size: int, text_size: int = 0) -> tuple[list[PageEntry], int]:
    """Monta a tabela: páginas de código (do executável, r-x) seguidas das de dados (rw-)."""
    pages: list[PageEntry] = []
    n_text = -(-text_size // page_size)
    for i in range(n_text):
        used = min(page_size, text_size - i * page_size)
        pages.append(PageEntry(i, used, prot="r-x", backing=FILE, file_offset=i * page_size, file_bytes=used))
    for j in range(-(-data_size // page_size)):
        pages.append(PageEntry(n_text + j, min(page_size, data_size - j * page_size)))
    return pages, n_text
