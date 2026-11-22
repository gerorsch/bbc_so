"""Memória RAM física simulada: um vetor de bytes endereçável.

    0x000000 ┌────────────────────────────┐
             │ Área reservada (fixa)       │ núcleo do SO + processos críticos
             │ alocação contígua           │ (registros base/limite, sem paginação)
    reserved ├────────────────────────────┤
             │ Área dinâmica (paginada)    │ molduras de tamanho fixo para as
             │ molduras 0, 1, 2, ...       │ páginas dos processos comuns
    total    └────────────────────────────┘

A RAM é volátil: não vai para a imagem da máquina. Desligar (sair do simulador)
ou reiniciar (reboot) apaga processos e memória; os discos permanecem.
"""

from ..fs.errors import FSError


class PhysicalRAM:
    def __init__(self, size: int):
        self.size = size
        self.data = bytearray(size)
        self.stats = {"bytes_read": 0, "bytes_written": 0, "bytes_moved": 0}

    def _check(self, addr: int, n: int) -> None:
        if addr < 0 or n < 0 or addr + n > self.size:
            raise FSError(f"endereço físico fora da RAM: 0x{addr:X} (+{n} B; RAM de {self.size} B)")

    def read(self, addr: int, n: int) -> bytes:
        self._check(addr, n)
        self.stats["bytes_read"] += n
        return bytes(self.data[addr:addr + n])

    def write(self, addr: int, data: bytes) -> None:
        self._check(addr, len(data))
        self.data[addr:addr + len(data)] = data
        self.stats["bytes_written"] += len(data)

    def fill(self, addr: int, n: int, byte: int = 0) -> None:
        self._check(addr, n)
        self.data[addr:addr + n] = bytes([byte]) * n

    def move(self, src: int, dst: int, n: int) -> None:
        """Copia n bytes de src para dst (as regiões podem se sobrepor, como no memmove)."""
        self._check(src, n)
        self._check(dst, n)
        self.data[dst:dst + n] = self.data[src:src + n]
        self.stats["bytes_moved"] += n
