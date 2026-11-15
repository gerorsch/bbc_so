"""Integridade de blocos: o "registro oficial" com o SHA-256 de cada bloco do volume.

Toda gravação feita pelo sistema de arquivos atualiza o hash do bloco; toda
leitura confere o hash. Uma gravação feita por fora (direto no disco, sem passar
pelo sistema de arquivos) deixa o hash desatualizado e é detectada — na leitura
e na varredura do antivírus. Quando o volume tem redundância (RAID 1/4/5), o bloco
adulterado é recuperado do espelho ou da paridade e regravado (auto-correção,
como no ZFS).

A tabela fica na área de metadados: cada bloco da tabela guarda (tamanho/32 − 1)
hashes e, no último slot, o SHA-256 do próprio bloco da tabela.
"""

import hashlib

from .errors import CorruptImageError, FSError
from .layout import HASH_SIZE, Layout


class IntegrityError(FSError):
    """Bloco cujo conteúdo não confere com o registro oficial e não pôde ser recuperado."""

    def __init__(self, block: int, message: str):
        super().__init__(message)
        self.block = block


def sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def encode_registry(hashes: list[bytes | None], layout: Layout) -> dict[int, bytes]:
    epb, bs = layout.hashes_per_block, layout.block_size
    blocks = {}
    for i in range(layout.integrity_blocks):
        body = b"".join((h or bytes(HASH_SIZE)) for h in hashes[i * epb:(i + 1) * epb])
        body = body.ljust(bs - HASH_SIZE, b"\0")
        blocks[layout.integrity_start + i] = body + sha256(body)
    return blocks


def decode_registry(raw_blocks: list[bytes], layout: Layout) -> list[bytes | None]:
    epb, bs = layout.hashes_per_block, layout.block_size
    hashes: list[bytes | None] = []
    for i, raw in enumerate(raw_blocks):
        body, check = raw[:bs - HASH_SIZE], raw[bs - HASH_SIZE:]
        if sha256(body) != check:
            raise CorruptImageError(f"tabela de integridade adulterada (bloco {layout.integrity_start + i}): "
                                    "o checksum próprio não confere")
        for j in range(epb):
            h = body[j * HASH_SIZE:(j + 1) * HASH_SIZE]
            hashes.append(h if any(h) else None)
    return hashes[:layout.num_blocks]


class ChecksummedDevice:
    """Envolve o volume: registra o hash de cada bloco gravado e confere a cada leitura."""

    def __init__(self, volume, layout: Layout):
        self.volume = volume
        self.layout = layout
        self.hashes: list[bytes | None] = [None] * layout.num_blocks
        self.alerts: list[str] = []  # alertas de segurança ainda não registrados no log
        self.verify = True

    @property
    def block_size(self) -> int:
        return self.volume.block_size

    @property
    def num_blocks(self) -> int:
        return self.volume.num_blocks

    def describe(self) -> str:
        return self.volume.describe()

    def snapshot(self):
        return self.volume.snapshot(), list(self.hashes)

    def restore(self, snap) -> None:
        vol_snap, self.hashes = snap
        self.volume.restore(vol_snap)

    def write_block(self, b: int, data: bytes, tag: str = "") -> None:
        data = data.ljust(self.block_size, b"\0")
        self.volume.write_block(b, data, tag)
        if self.layout.covered(b):
            self.hashes[b] = sha256(data)

    def discard(self, b: int) -> None:
        self.volume.discard(b)
        if self.layout.covered(b):
            self.hashes[b] = None

    def read_block(self, b: int, tag: str = "") -> bytes:
        data = self.volume.read_block(b, tag)
        expected = self.hashes[b]
        if self.verify and expected is not None and sha256(data) != expected:
            return self._heal(b, expected, tag)
        return data

    def _heal(self, b: int, expected: bytes, tag: str) -> bytes:
        """O bloco lido não confere: tenta as cópias redundantes do volume (espelho / paridade)."""
        for alt in self.volume.alternatives(b, tag):
            if sha256(alt) == expected:
                self.volume.repair_block(b, alt, tag=f"auto-correção: {tag}")
                msg = (f"bloco {b} ({tag}): hash difere do registro oficial — "
                       f"conteúdo recuperado da redundância do {self.volume.describe()} e regravado")
                self.alerts.append(msg)
                self.volume.log.event("integridade", msg + " [AUTO-CORREÇÃO]")
                return alt
        msg = (f"bloco {b} ({tag}): hash difere do registro oficial — possível "
               "modificação direta não autorizada no disco")
        self.alerts.append(msg)
        raise IntegrityError(b, f"leitura bloqueada: o bloco {b} ({tag}) foi alterado fora do sistema de "
                                "arquivos (hash difere do registro oficial). Execute 'antivirus_scan'.")
