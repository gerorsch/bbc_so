"""Formato em disco do sistema de arquivos (área de metadados no início do volume).

    Bloco 0           superbloco (geometria, estratégia, onde fica cada região; checksum próprio)
    Blocos seguintes  bitmap de blocos livres (1 bit por bloco)
                      tabela FAT (só na alocação encadeada; 4 bytes por bloco)
                      tabela de i-nodes (registros de 64 bytes)
                      tabela de integridade (SHA-256 de cada bloco: o "registro oficial")
    Restante          área de dados (arquivos, diretórios e blocos de índice)
"""

import hashlib
import struct
from dataclasses import dataclass

from .errors import CorruptImageError, FSError
from .inode import DIR, FILE, Inode

FS_MAGIC = b"SIMOSFS3"
FS_VERSION = 3
STRATEGY_CODES = {"contiguous": 1, "fat": 2, "indexed": 3}
STRATEGY_NAMES = {v: k for k, v in STRATEGY_CODES.items()}

SUPERBLOCK = struct.Struct("<8sHBx12I32s")  # ... + SHA-256 do próprio superbloco
HASH_SIZE = 32  # SHA-256

# I-node em disco (64 bytes): tipo, flags, modo, uid, gid, tamanho, criação, modificação,
# dois campos de alocação (contígua: início/comprimento; FAT: 1º bloco; indexada: bloco de índice).
INODE = struct.Struct("<BBHHHQddii24x")
INODE_SIZE = INODE.size
TYPE_CODES = {FILE: 1, DIR: 2}
TYPE_NAMES = {v: k for k, v in TYPE_CODES.items()}

FAT_ENTRY = struct.Struct("<i")


@dataclass
class Layout:
    block_size: int
    num_blocks: int
    strategy: str
    inode_count: int
    bitmap_start: int
    bitmap_blocks: int
    fat_start: int
    fat_blocks: int
    itable_start: int
    itable_blocks: int
    integrity_start: int
    integrity_blocks: int
    data_start: int

    @property
    def inodes_per_block(self) -> int:
        return self.block_size // INODE_SIZE

    @property
    def hashes_per_block(self) -> int:
        """Entradas por bloco da tabela de integridade (o último slot guarda o hash do próprio bloco)."""
        return self.block_size // HASH_SIZE - 1

    def covered(self, block: int) -> bool:
        """O bloco tem hash no registro? (superbloco e tabela de integridade têm checksum próprio.)"""
        return block != 0 and not self.integrity_start <= block < self.data_start

    @classmethod
    def compute(cls, block_size: int, num_blocks: int, strategy: str,
                inode_count: int | None = None) -> "Layout":
        ipb = block_size // INODE_SIZE
        if ipb == 0:
            raise FSError(f"bloco de {block_size} B é menor que um i-node ({INODE_SIZE} B)")
        bitmap_blocks = -(-num_blocks // (8 * block_size))
        fat_blocks = -(-num_blocks * FAT_ENTRY.size // block_size) if strategy == "fat" else 0
        wanted = inode_count or max(16, num_blocks // 2)
        itable_blocks = -(-wanted // ipb)
        integrity_blocks = -(-num_blocks // (block_size // HASH_SIZE - 1))
        bitmap_start = 1
        fat_start = bitmap_start + bitmap_blocks
        itable_start = fat_start + fat_blocks
        integrity_start = itable_start + itable_blocks
        data_start = integrity_start + integrity_blocks
        if data_start > num_blocks - 2:
            raise FSError(f"volume pequeno demais: os metadados ocupariam {data_start} de "
                          f"{num_blocks} blocos")
        return cls(block_size, num_blocks, strategy, itable_blocks * ipb, bitmap_start,
                   bitmap_blocks, fat_start, fat_blocks, itable_start, itable_blocks,
                   integrity_start, integrity_blocks, data_start)

    def region_of(self, block: int) -> str | None:
        """Nome da região de metadados que contém o bloco (None se for área de dados)."""
        if block == 0:
            return "superbloco"
        if self.bitmap_start <= block < self.fat_start:
            return "bitmap"
        if self.fat_start <= block < self.itable_start:
            return "fat"
        if self.itable_start <= block < self.integrity_start:
            return "inodes"
        if self.integrity_start <= block < self.data_start:
            return "integridade"
        return None

    # ---------- superbloco ----------
    def _superblock_fields(self) -> tuple:
        return (FS_MAGIC, FS_VERSION, STRATEGY_CODES[self.strategy], self.block_size, self.num_blocks,
                self.inode_count, self.bitmap_start, self.bitmap_blocks, self.fat_start,
                self.fat_blocks, self.itable_start, self.itable_blocks, self.integrity_start,
                self.integrity_blocks, self.data_start)

    def encode_superblock(self) -> bytes:
        unsigned = SUPERBLOCK.pack(*self._superblock_fields(), bytes(HASH_SIZE))
        return SUPERBLOCK.pack(*self._superblock_fields(), hashlib.sha256(unsigned).digest())

    @classmethod
    def decode_superblock(cls, raw: bytes) -> "Layout":
        *fields, checksum = SUPERBLOCK.unpack_from(raw, 0)
        magic, version, code, *rest = fields
        if magic != FS_MAGIC:
            raise CorruptImageError("superbloco inválido: o volume não contém um sistema de arquivos SimOS "
                                    "desta versão (formate novamente)")
        if version != FS_VERSION or code not in STRATEGY_NAMES:
            raise CorruptImageError("superbloco com versão ou estratégia desconhecida")
        if hashlib.sha256(SUPERBLOCK.pack(*fields, bytes(HASH_SIZE))).digest() != checksum:
            raise CorruptImageError("superbloco adulterado: o checksum SHA-256 não confere")
        bs, nb, icount, bm_s, bm_n, fat_s, fat_n, it_s, it_n, ig_s, ig_n, data_s = rest
        return cls(bs, nb, STRATEGY_NAMES[code], icount, bm_s, bm_n, fat_s, fat_n, it_s, it_n,
                   ig_s, ig_n, data_s)


def encode_bitmap(bitmap: bytearray, n_blocks: int, block_size: int) -> bytes:
    packed = bytearray(n_blocks * block_size)
    for i, used in enumerate(bitmap):
        if used:
            packed[i // 8] |= 1 << (i % 8)
    return bytes(packed)


def decode_bitmap(raw: bytes, num_blocks: int) -> bytearray:
    return bytearray((raw[i // 8] >> (i % 8)) & 1 for i in range(num_blocks))


def encode_fat(fat: list[int], n_blocks: int, block_size: int) -> bytes:
    return b"".join(FAT_ENTRY.pack(v) for v in fat).ljust(n_blocks * block_size, b"\0")


def decode_fat(raw: bytes, num_blocks: int) -> list[int]:
    return [FAT_ENTRY.unpack_from(raw, i * FAT_ENTRY.size)[0] for i in range(num_blocks)]


def encode_inode(inode: Inode | None, a0: int = -1, a1: int = -1) -> bytes:
    if inode is None:
        return bytes(INODE_SIZE)
    return INODE.pack(TYPE_CODES[inode.type], inode.flags, inode.mode, inode.uid, inode.gid,
                      inode.size, inode.created, inode.modified, a0, a1)


def decode_inode(raw: bytes, offset: int, inode_id: int) -> tuple[Inode, int, int] | None:
    code, flags, mode, uid, gid, size, created, modified, a0, a1 = INODE.unpack_from(raw, offset)
    if code == 0:
        return None
    if code not in TYPE_NAMES:
        raise CorruptImageError(f"i-node {inode_id} com tipo inválido ({code})")
    inode = Inode(id=inode_id, type=TYPE_NAMES[code], size=size, created=created,
                  modified=modified, flags=flags, mode=mode, uid=uid, gid=gid)
    return inode, a0, a1
