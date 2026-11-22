"""Área de swap: um arquivo do próprio sistema de arquivos (como o /swapfile do Linux).

O arquivo é criado pelo `swapon` (root:root, 600) e dividido em slots do tamanho de
uma página. O slot 0 guarda o cabeçalho (assinatura, tamanho de página, slots),
como faz o mkswap; os demais recebem páginas expulsas da RAM.

Integração com as etapas anteriores:
  * os blocos do swap são alocados pela estratégia do sistema de arquivos (Etapa 1)
    e o mapeamento slot → blocos é consultado a cada acesso (o defrag pode movê-los);
  * cada página gravada/lida vira requisição de E/S nos discos, escalonada pelo
    braço do HDD, espalhada pelo RAID ou gravada fora do lugar no SSD (Etapa 2);
  * as páginas são cifradas com uma chave efêmera, gerada no boot e mantida só na
    RAM, e autenticadas com HMAC — depois de desligar a máquina o conteúdo do swap
    é ilegível, e uma alteração direta no disco é detectada (Etapa 3); os blocos
    também entram no registro oficial de integridade.
"""

import hashlib
import hmac
import os
import struct

from ..fs.errors import FSError
from ..security.crypto import stream_xor

SWAP_MAGIC = b"SIMOS-SWAPSPACE1"
HEADER = struct.Struct("<16sIII")  # assinatura, versão, tamanho da página, total de slots
SWAP_VERSION = 1
MIN_SLOTS = 2  # cabeçalho + 1 página


class SwapError(FSError):
    pass


class SwapFullError(SwapError):
    pass


class SwapArea:
    def __init__(self, fs, inode_id: int, path: str, page_size: int):
        self.fs = fs
        self.inode_id = inode_id
        self.path = path
        self.page_size = page_size
        self.blocks_per_slot = -(-page_size // fs.block_size)
        self.total_slots = fs.inodes[inode_id].size // (self.blocks_per_slot * fs.block_size)
        if self.total_slots < MIN_SLOTS:
            raise SwapError(f"'{path}' é pequeno demais para swap (mínimo {MIN_SLOTS} páginas de {page_size} B)")
        self.owner: dict[int, tuple[int, int]] = {}  # slot -> (pid, página)
        self.meta: dict[int, tuple[int, bytes]] = {}  # slot -> (geração, HMAC)
        self._gen = 0
        material = os.urandom(64)  # chave efêmera: nunca vai para o disco
        self.enc_key, self.mac_key = material[:32], material[32:]
        self.stats = {"writes": 0, "reads": 0}

    # ================================================================ formato
    @property
    def slots(self) -> int:
        """Slots disponíveis para páginas (o slot 0 é o cabeçalho)."""
        return self.total_slots - 1

    @property
    def used(self) -> int:
        return len(self.owner)

    @property
    def free(self) -> int:
        return self.slots - self.used

    def _header(self) -> bytes:
        return HEADER.pack(SWAP_MAGIC, SWAP_VERSION, self.page_size, self.total_slots)

    def initialize(self) -> bool:
        """Confere a assinatura do slot 0; regrava o cabeçalho (mkswap) se faltar ou não servir.

        Devolve True se o cabeçalho precisou ser (re)gravado.
        """
        raw = self._read_raw(0, "swap: cabeçalho")
        if raw[:HEADER.size] == self._header():
            return False
        with self.fs.transaction():
            self._write_raw(0, self._header(), "swap: cabeçalho (mkswap)")
        return True

    def blocks(self, slot: int) -> list[int]:
        """Blocos lógicos do volume que guardam o slot (consulta o mapa atual do arquivo)."""
        data = self.fs.blocks_of(self.fs.inodes[self.inode_id])[1]
        first = slot * self.blocks_per_slot
        return data[first:first + self.blocks_per_slot]

    def _read_raw(self, slot: int, tag: str) -> bytes:
        dev = self.fs.dev
        blocks = self.blocks(slot)
        raw = b"".join(dev.read_block(b, tag=f"{tag} (bloco {i + 1}/{len(blocks)})" if len(blocks) > 1 else tag)
                       for i, b in enumerate(blocks))
        return raw[:self.page_size]

    def _write_raw(self, slot: int, data: bytes, tag: str) -> list[int]:
        bs, dev = self.fs.block_size, self.fs.dev
        blocks = self.blocks(slot)
        for i, b in enumerate(blocks):
            dev.write_block(b, data[i * bs:(i + 1) * bs],
                            tag=f"{tag} (bloco {i + 1}/{len(blocks)})" if len(blocks) > 1 else tag)
        return blocks

    # ================================================================ slots
    def alloc(self, pid: int, page: int) -> int:
        slot = next((s for s in range(1, self.total_slots) if s not in self.owner), None)
        if slot is None:
            raise SwapFullError(f"área de swap cheia ({self.slots} páginas em {self.path})")
        self.owner[slot] = (pid, page)
        return slot

    def release(self, slot: int) -> None:
        self.owner.pop(slot, None)
        self.meta.pop(slot, None)

    def holder(self, slot: int) -> tuple[int, int] | None:
        return self.owner.get(slot)

    # ================================================================ páginas (cifradas)
    def _nonce(self, slot: int, gen: int) -> bytes:
        return struct.pack("<QQ", slot, gen)

    def write_page(self, slot: int, data: bytes, tag: str) -> list[int]:
        self._gen += 1
        nonce = self._nonce(slot, self._gen)
        cipher = stream_xor(self.enc_key, nonce, data.ljust(self.page_size, b"\0"))
        with self.fs.transaction():  # atualiza também o registro de integridade dos blocos
            blocks = self._write_raw(slot, cipher, tag)
        self.meta[slot] = (self._gen, hmac.new(self.mac_key, nonce + cipher, hashlib.sha256).digest())
        self.stats["writes"] += 1
        return blocks

    def read_page(self, slot: int, tag: str) -> bytes:
        if slot not in self.meta:
            raise SwapError(f"slot {slot} do swap não contém página válida")
        gen, tag_mac = self.meta[slot]
        cipher = self._read_raw(slot, tag)
        nonce = self._nonce(slot, gen)
        if not hmac.compare_digest(tag_mac, hmac.new(self.mac_key, nonce + cipher, hashlib.sha256).digest()):
            raise SwapError(f"página do slot {slot} do swap foi adulterada no disco (HMAC não confere)")
        self.stats["reads"] += 1
        return stream_xor(self.enc_key, nonce, cipher)
