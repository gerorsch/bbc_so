"""Gerência de memória do SimOS: modelo híbrido.

    RAM física
    ├── área reservada (fixa)   núcleo do SO + processos críticos
    │                           alocação contígua (first/best/worst-fit), registros
    │                           base/limite, fragmentação externa e compactação
    └── área dinâmica           memória virtual dos processos comuns
                                paginação por demanda, tabela de páginas, page faults,
                                substituição (FIFO, LRU, Segunda Chance) e swap

A memória virtual usa o disco como memória secundária: as páginas de código vêm do
executável no sistema de arquivos e as páginas de dados modificadas que saem da RAM
vão para o arquivo de swap (ver swap.py). Toda essa E/S passa pela fila e pelo
escalonador dos discos da Etapa 2.
"""

import hashlib
from dataclasses import dataclass, field

from ..fs.errors import FSError
from ..fs.inode import FLAG_SWAP
from ..fs.units import fmt_size
from ..hw.ram import PhysicalRAM
from ..proc.process import KERNEL, Process
from .contiguous import ContiguousArea, normalize_fit
from .paging import FILE, AddressSpace, PageEntry, build_pages
from .replacement import make_policy
from .swap import MIN_SLOTS, SwapArea, SwapError

KB, MB = 1024, 1024 * 1024
MAX_PAGES = 4096  # espaço de endereçamento máximo de um processo (em páginas)
READ_PREVIEW = 32  # bytes mostrados numa leitura
MEMORY_ACCESS_NS = 100  # acesso à RAM (valor de livro-texto)
FAULT_SERVICE_NS = {"hdd": 8_000_000, "ssd": 100_000}  # atendimento de uma falta: HDD 8 ms, SSD 0,1 ms
R_RESET_MS = 20  # interrupção periódica do relógio: o kernel zera os bits R (envelhecimento)
FSTAB = "/etc/fstab"
DEFAULT_SWAPFILE = "/swapfile"
FSTAB_HEADER = ("# /etc/fstab — áreas de swap ativadas no boot (mantido por swapon/swapoff)\n"
                "# <arquivo>  <tipo>  <opções>\n")
OPS = {"r": "leitura", "w": "escrita", "x": "execução", "t": "tradução"}


class MemError(FSError):
    pass


class OutOfMemoryError(MemError):
    pass


@dataclass
class FrameSlot:
    """O que ocupa uma moldura da RAM dinâmica."""
    proc: Process
    entry: PageEntry

    @property
    def label(self) -> str:
        return f"Página Lógica {self.entry.page} do PID {self.proc.pid}"


@dataclass
class Step:
    kind: str  # info | hit | miss | fault | policy | evict | load | update
    text: str


@dataclass
class AccessResult:
    proc: Process
    op: str
    vaddr: int
    page: int | None = None
    offset: int = 0
    frame: int | None = None
    paddr: int | None = None
    hit: bool = False
    fault: bool = False
    ram_full: bool = False
    source: str | None = None  # zero-fill | arquivo | swap
    victim: tuple | None = None  # (processo, página, moldura, "swap" | "descartada")
    victim_age: int | None = None  # há quantos ms a vítima não era usada
    data: bytes | None = None
    violation: str | None = None  # falha de segmentação / proteção
    killed: bool = False
    t: int = 0  # instante da referência (ms)
    steps: list[Step] = field(default_factory=list)

    def add(self, kind: str, text: str) -> None:
        self.steps.append(Step(kind, text))


@dataclass
class Relocation:
    region: object
    old: int
    new: int
    preserved: bool


class MemoryManager:
    def __init__(self, config, clock, procs, fs=None, policy: str = "lru", fit: str = "first"):
        self.page_size = config.page_size
        self.reserved_size = config.ram_reserved
        self.kernel_size = config.ram_kernel
        self.virtual_size = config.ram_virtual
        self.disk_type = config.disk_type
        self.ram = PhysicalRAM(self.reserved_size + self.virtual_size)
        self.reserved = ContiguousArea(0, self.reserved_size)
        self.n_frames = self.virtual_size // self.page_size
        self.frames: list[FrameSlot | None] = [None] * self.n_frames
        self.policy = make_policy(policy)
        self.fit = normalize_fit(fit)
        self.clock = clock
        self.procs = procs
        self.fs = fs
        self.swap: SwapArea | None = None
        self.stats = dict(refs=0, hits=0, faults=0, zero_fill=0, file_loads=0, swap_in=0, swap_out=0,
                          discards=0, evictions=0)
        self.report_every = 0  # relatório periódico a cada N ms (0 = desligado)
        self.next_report = 0
        self._program_users: dict[int, set[int]] = {}  # i-node do executável -> PIDs
        self._last_r_reset = 0

    # ================================================================ geometria
    @property
    def dynamic_base(self) -> int:
        return self.reserved_size

    def frame_addr(self, frame: int) -> int:
        return self.dynamic_base + frame * self.page_size

    @property
    def free_frames(self) -> int:
        return sum(1 for f in self.frames if f is None)

    def paged_processes(self) -> list[Process]:
        return [p for p in self.procs if p.paged]

    def set_policy(self, key: str) -> None:
        self.policy = make_policy(key)

    # ================================================================ área reservada
    def _fill(self, region, name: str) -> None:
        """Conteúdo simulado do processo crítico (para provar que a compactação o preserva)."""
        pattern = f"<{name}:{region.pid}>".encode()
        self.ram.write(region.start, (pattern * (region.size // len(pattern) + 1))[:region.size])

    def load_kernel(self, proc: Process) -> None:
        proc.region = self.reserved.allocate(self.kernel_size, proc.pid, proc.name, at=0)
        self._fill(proc.region, "SIMOS-KERNEL")

    def create_critical(self, proc: Process, size: int):
        proc.region = self.reserved.allocate(size, proc.pid, proc.name, self.fit)
        self._fill(proc.region, proc.name)
        return proc.region

    def _digest(self, region) -> bytes:
        return hashlib.sha256(self.ram.data[region.start:region.end]).digest()

    def compact_reserved(self) -> list[Relocation]:
        before = {r.pid: self._digest(r) for r in self.reserved.regions}
        moves = self.reserved.compact(self.ram.move)
        for h in self.reserved.holes():  # o espaço que ficou livre é zerado (não vaza dados)
            self.ram.fill(h.start, h.size, 0)
        return [Relocation(r, old, new, self._digest(r) == before[r.pid]) for r, old, new in moves]

    # ================================================================ memória virtual
    def create_paged(self, proc: Process, data_size: int, program: tuple[int, str, int] | None = None) -> AddressSpace:
        """Gera a tabela de páginas sem alocar molduras (alocação por demanda)."""
        text_size = program[2] if program else 0
        pages, n_text = build_pages(self.page_size, data_size, text_size)
        if not pages:
            raise MemError("o processo precisa de ao menos 1 byte (informe --size ou --program)")
        if len(pages) > MAX_PAGES:
            raise MemError(f"espaço de endereçamento grande demais: {len(pages)} páginas (máximo {MAX_PAGES})")
        proc.space = AddressSpace(self.page_size, pages, n_text,
                                  program[0] if program else None, program[1] if program else None)
        if program:
            users = self._program_users.setdefault(program[0], set())
            users.add(proc.pid)
            if self.fs is not None:
                self.fs.busy[program[0]] = f"executável do processo {proc.label} (texto ocupado)"
        return proc.space

    def release(self, proc: Process) -> dict:
        """Devolve a memória do processo (as molduras são zeradas antes de serem reaproveitadas)."""
        if proc.region is not None:
            region = proc.region
            self.reserved.release(proc.pid)
            self.ram.fill(region.start, region.size, 0)
            proc.region = None
            return {"region": region}
        space = proc.space
        frames = slots = 0
        for e in space.pages:
            if e.present:
                self.frames[e.frame] = None
                self.ram.fill(self.frame_addr(e.frame), self.page_size, 0)
                e.present, e.frame = False, None
                frames += 1
            if e.swap_slot is not None:
                if self.swap is not None:
                    self.swap.release(e.swap_slot)
                e.swap_slot = None
                slots += 1
        if space.program_inode is not None:
            users = self._program_users.get(space.program_inode, set())
            users.discard(proc.pid)
            if not users:
                self._program_users.pop(space.program_inode, None)
                if self.fs is not None:
                    self.fs.busy.pop(space.program_inode, None)
            else:
                other = self.procs.procs[min(users)]
                self.fs.busy[space.program_inode] = f"executável do processo {other.label} (texto ocupado)"
        return {"frames": frames, "slots": slots}

    # ================================================================ acesso à memória
    def access(self, proc: Process, vaddr: int, op: str = "r", data: bytes | None = None) -> AccessResult:
        """Uma referência à memória feita pelo processo (passa pela MMU)."""
        now = self.clock.tick()
        self._age_reference_bits(now)
        self.stats["refs"] += 1
        proc.stats["refs"] += 1
        r = AccessResult(proc, op, vaddr, t=now)
        if proc.region is not None:
            return self._contiguous_access(proc, vaddr, op, data, r)
        return self._paged_access(proc, vaddr, op, data, r, now)

    def _age_reference_bits(self, now: int) -> None:
        """A cada R_RESET_MS o relógio zera os bits R: R=1 passa a significar "usada recentemente".

        Sem isso, depois de algum tempo todas as páginas teriam R=1 e a Segunda Chance
        viraria um FIFO (o ponteiro daria a volta inteira zerando os bits).
        """
        if now - self._last_r_reset >= R_RESET_MS:
            for s in self.frames:
                if s is not None:
                    s.entry.referenced = False
            self._last_r_reset = now - now % R_RESET_MS

    def _contiguous_access(self, proc, vaddr, op, data, r):
        reg = proc.region
        r.offset = vaddr
        if not 0 <= vaddr < reg.size:
            r.violation = (f"violação de limite: deslocamento 0x{vaddr:X} fora do registro limite "
                           f"({reg.size} B) de {proc.label}")
            return r
        r.paddr, r.hit = reg.start + vaddr, True
        r.add("info", f"{proc.name} é crítico (área reservada, sem paginação): físico = base 0x{reg.start:06X} + "
                      f"deslocamento 0x{vaddr:X} = 0x{r.paddr:06X} (limite {fmt_size(reg.size)}) [OK]")
        self._do_access(r, op, data, reg.end - r.paddr)
        return r

    def _paged_access(self, proc, vaddr, op, data, r, now):
        sp = proc.space
        page, offset = sp.split(vaddr)
        r.page, r.offset = page, offset
        if vaddr < 0 or page >= len(sp.pages):
            r.violation = (f"falha de segmentação: endereço 0x{vaddr:X} (página {page}) fora do espaço de "
                           f"endereçamento de {proc.label} (páginas 0–{len(sp.pages) - 1})")
            return r
        e = sp.pages[page]
        if op in ("r", "w", "x") and not e.can(op):
            r.violation = (f"violação de proteção: {OPS[op]} na Página Lógica {page} de {proc.label}, "
                           f"que é {e.prot}")
            return r
        e.accesses += 1
        sp.stats["refs"] += 1
        r.add("info", f"{proc.name} requisita acesso à Página Lógica {page}...")
        if e.present:
            r.hit = True
            self.stats["hits"] += 1
            r.add("hit", f"- Consulta Tabela de Páginas -> Página Lógica {page} está na Moldura Física {e.frame} "
                         f"(bit V=1) [HIT]")
        else:
            r.add("miss", f"- Consulta Tabela de Páginas -> Página Lógica {page} NÃO ESTÁ NA RAM!")
            self._page_fault(proc, e, r, now)
        e.referenced, e.last_access = True, now
        if op == "w":
            e.dirty = True
        r.frame = e.frame
        r.paddr = self.frame_addr(e.frame) + offset
        self._do_access(r, op, data, self.page_size - offset)
        return r

    def _do_access(self, r: AccessResult, op: str, data: bytes | None, room: int) -> None:
        if op == "w":
            payload = (data or b"")[:room]
            self.ram.write(r.paddr, payload)
            r.data = payload
        elif op in ("r", "x"):
            r.data = self.ram.read(r.paddr, min(READ_PREVIEW, room))

    # ================================================================ falta de página
    def _free_frame(self) -> int | None:
        return next((i for i, f in enumerate(self.frames) if f is None), None)

    def _evictable(self) -> list[int]:
        """Molduras que podem ser liberadas: limpas, ou sujas com lugar no swap."""
        out = []
        for i, s in enumerate(self.frames):
            if s is None:
                continue
            e = s.entry
            if not e.dirty or (self.swap is not None and (e.swap_slot is not None or self.swap.free > 0)):
                out.append(i)
        return out

    def _page_fault(self, proc: Process, e: PageEntry, r: AccessResult, now: int) -> None:
        r.fault = True
        self.stats["faults"] += 1
        proc.stats["faults"] += 1
        proc.space.stats["faults"] += 1
        e.faults += 1
        r.add("fault", f"[PAGE FAULT DETECTADO]: Página Lógica {e.page} ausente na RAM!")
        frame = self._free_frame()
        if frame is None:
            r.ram_full = True
            candidates = self._evictable()
            if not candidates:
                why = ("não há área de swap ativa (use 'swapon --size 64KB')" if self.swap is None
                       else f"a área de swap está cheia ({self.swap.slots} páginas)")
                raise OutOfMemoryError(f"memória esgotada: todas as {self.n_frames} molduras guardam páginas "
                                       f"modificadas e {why}")
            r.add("info", f"Memória RAM cheia. Executando Substituição de Página (Algoritmo {self.policy.label}):")
            if len(candidates) < self.n_frames:
                why = "sem swap ativo" if self.swap is None else "swap cheio"
                r.add("policy", f"- {why}: {self.n_frames - len(candidates)} molduras com páginas modificadas (M=1) "
                                f"não podem ser liberadas; {len(candidates)} candidatas (páginas limpas).")
            frame, why = self.policy.victim(self.frames, candidates, now)
            for line in why:
                r.add("policy", f"- {line}" if not line.startswith(" ") else line)
            self._evict(frame, r)
        else:
            r.add("info", f"- Moldura livre disponível: Moldura Física {frame} (RAM Dinâmica).")
        self._load(proc, e, frame, r, now)

    def _evict(self, frame: int, r: AccessResult) -> None:
        slot_info = self.frames[frame]
        proc, e = slot_info.proc, slot_info.entry
        addr = self.frame_addr(frame)
        who = slot_info.label
        self.stats["evictions"] += 1
        if e.dirty:
            if e.swap_slot is None:
                e.swap_slot = self.swap.alloc(proc.pid, e.page)
            blocks = self.swap.write_page(e.swap_slot, self.ram.read(addr, self.page_size),
                                          tag=f"swap: saída da página {e.page} do PID {proc.pid} (slot {e.swap_slot})")
            self.stats["swap_out"] += 1
            where = ", ".join(map(str, blocks))
            r.add("evict", f"- Removendo {who} da RAM -> Salvando no Swap (Disco) "
                           f"[M=1 | slot {e.swap_slot} de {self.swap.path}, bloco(s) {where}].")
            action = "swap"
        else:
            if e.swap_slot is not None:
                reason = "a cópia no swap continua válida"
            elif e.backing == FILE:
                reason = "será relida do executável"
            else:
                reason = "nunca foi modificada: volta como página zerada"
            r.add("evict", f"- Removendo {who} da RAM -> página limpa (M=0): descartada sem E/S ({reason}).")
            self.stats["discards"] += 1
            action = "descartada"
        e.present, e.frame, e.referenced, e.dirty = False, None, False, False
        self.frames[frame] = None
        r.victim = (proc, e.page, frame, action)
        r.victim_age = self.clock.now - e.last_access if e.last_access is not None else None

    def _load(self, proc: Process, e: PageEntry, frame: int, r: AccessResult, now: int) -> None:
        if e.swap_slot is not None and self.swap is not None and e.swap_slot in self.swap.meta:
            data = self.swap.read_page(e.swap_slot, tag=f"swap: entrada da página {e.page} do PID {proc.pid} "
                                                        f"(slot {e.swap_slot})")
            source = "swap"
            self.stats["swap_in"] += 1
            r.add("load", f"- Carregando Página Lógica {e.page} do {proc.name} na Moldura Física {frame} (RAM Dinâmica) "
                          f"<- Swap (slot {e.swap_slot}, cifrado: HMAC conferido).")
        elif e.backing == FILE:
            data = self._read_program_page(proc, e)
            source = "arquivo"
            self.stats["file_loads"] += 1
            r.add("load", f"- Carregando Página Lógica {e.page} do {proc.name} na Moldura Física {frame} (RAM Dinâmica) "
                          f"<- executável '{proc.space.program_path}' no disco.")
        else:
            data = b""
            source = "zero-fill"
            self.stats["zero_fill"] += 1
            r.add("load", f"- Carregando Página Lógica {e.page} do {proc.name} na Moldura Física {frame} (RAM Dinâmica) "
                          "<- página nova: preenchida com zeros (demand-zero, sem E/S).")
        self.ram.write(self.frame_addr(frame), data.ljust(self.page_size, b"\0"))
        e.present, e.frame, e.loaded_at, e.last_access, e.referenced, e.dirty = True, frame, now, now, True, False
        self.frames[frame] = FrameSlot(proc, e)
        r.source = source
        r.add("update", f"- Tabela de Páginas atualizada: Página Lógica {e.page} ---> Moldura Física {frame}.")

    def _read_program_page(self, proc: Process, e: PageEntry) -> bytes:
        fs = self._fs()
        inode = fs.inodes.get(proc.space.program_inode)
        if inode is None:
            raise MemError(f"o executável de {proc.label} não existe mais")
        bs = fs.block_size
        blocks = fs.blocks_of(inode)[1]
        first = e.file_offset // bs
        last = (e.file_offset + e.file_bytes - 1) // bs
        path = proc.space.program_path
        raw = b"".join(
            fs.dev.read_block(blocks[i], tag=f"paginação: página {e.page} do PID {proc.pid} ← '{path}' "
                                             f"(bloco {i + 1} do arquivo)")
            for i in range(first, last + 1))
        start = e.file_offset - first * bs
        return raw[start:start + e.file_bytes]

    # ================================================================ swap
    def _fs(self):
        if self.fs is None:
            raise MemError("sistema de arquivos indisponível: não há onde guardar o swap")
        return self.fs

    def swapon(self, path: str = DEFAULT_SWAPFILE, size: int | None = None, persist: bool = True) -> dict:
        fs = self._fs()
        if self.swap is not None:
            raise MemError(f"o swap já está ativo em {self.swap.path} (use swapoff antes)")
        created = False
        if not fs.exists(path):
            if size is None:
                raise MemError(f"'{path}' não existe: informe --size para criar o arquivo de swap")
            slot_bytes = -(-self.page_size // fs.block_size) * fs.block_size
            slots = size // self.page_size
            if slots < MIN_SLOTS:
                raise MemError(f"swap pequeno demais: mínimo {MIN_SLOTS} páginas ({fmt_size(MIN_SLOTS * self.page_size)}),"
                               " a primeira guarda o cabeçalho")
            fs.create(path, bytes(slots * slot_bytes), uid=0, gid=0, mode=0o600, flags=FLAG_SWAP)
            created = True
        inode = fs.resolve(path)
        if inode.is_dir or not inode.is_swap:
            raise MemError(f"'{path}' não é um arquivo de swap (só arquivos criados pelo swapon podem ser usados)")
        area = SwapArea(fs, inode.id, fs.path_of(inode), self.page_size)
        rewritten = area.initialize()
        fs.busy[inode.id] = "área de swap ativa (desative com swapoff)"
        self.swap = area
        if persist:
            self._fstab_update(area.path, add=True)
        return {"area": area, "created": created, "rewritten": rewritten}

    def swapoff(self) -> dict:
        swap = self.swap
        if swap is None:
            raise MemError("não há área de swap ativa")
        pending = [(p, e) for p in self.paged_processes() for e in p.space.pages
                   if e.swap_slot is not None and not e.present]
        if len(pending) > self.free_frames:
            raise MemError(f"swapoff impossível: {len(pending)} páginas estão só no swap e há apenas "
                           f"{self.free_frames} molduras livres na RAM (encerre processos antes)")
        r = AccessResult(None, "t", 0)
        for p, e in pending:
            self._load(p, e, self._free_frame(), r, self.clock.now)
            e.dirty = True  # a única cópia agora é a da RAM
        for p in self.paged_processes():
            for e in p.space.pages:
                if e.swap_slot is not None:
                    e.dirty = e.dirty or e.present
                    e.swap_slot = None
        self.fs.busy.pop(swap.inode_id, None)
        self.swap = None
        self._fstab_update(swap.path, add=False)
        return {"path": swap.path, "restored": len(pending)}

    def _fstab_lines(self) -> list[str]:
        fs = self.fs
        if fs is None or not fs.exists(FSTAB):
            return []
        return fs.read(FSTAB).decode(errors="replace").splitlines()

    def _fstab_update(self, path: str, add: bool) -> None:
        fs = self.fs
        lines = [ln for ln in self._fstab_lines() if ln.strip() and not ln.startswith("#")]
        entries = [ln for ln in lines if not (ln.split()[:2] == [path, "swap"])]
        if add:
            entries.append(f"{path}  swap  cifrado")
        content = (FSTAB_HEADER + "".join(f"{ln}\n" for ln in entries)).encode()
        if fs.exists(FSTAB):
            if fs.read(FSTAB) != content:
                fs.write(FSTAB, content)
        elif add and fs.exists("/etc"):
            fs.create(FSTAB, content, mode=0o644)

    def boot_swap(self) -> list[str]:
        """Ativa as áreas de swap listadas em /etc/fstab (como o init faz no boot)."""
        messages = []
        for line in self._fstab_lines():
            parts = line.split()
            if not parts or parts[0].startswith("#") or len(parts) < 2 or parts[1] != "swap":
                continue
            try:
                info = self.swapon(parts[0], persist=False)
            except (FSError, SwapError) as e:
                messages.append(f"swap de {FSTAB} não ativado: {e}")
                continue
            area = info["area"]
            messages.append(f"swap ativado ({FSTAB}): {area.path} — {area.slots} páginas de "
                            f"{fmt_size(self.page_size)}, cifradas com chave efêmera"
                            + (" (cabeçalho regravado)" if info["rewritten"] else ""))
            break  # uma área de swap
        return messages

    # ================================================================ relatórios
    def internal_fragmentation(self) -> list[tuple[Process, PageEntry]]:
        return [(p, e) for p in self.paged_processes() for e in p.space.underused()]

    def internal_waste(self) -> tuple[int, int]:
        """(desperdício no espaço virtual, desperdício nas páginas residentes na RAM)."""
        virtual = resident = 0
        for p, e in self.internal_fragmentation():
            waste = self.page_size - e.used
            virtual += waste
            if e.present:
                resident += waste
        return virtual, resident

    def effective_access_time(self) -> tuple[float, float, int]:
        """(taxa de faltas p, EAT em ns, tempo de atendimento de uma falta em ns)."""
        refs = self.stats["refs"]
        p = self.stats["faults"] / refs if refs else 0.0
        service = FAULT_SERVICE_NS.get(self.disk_type, FAULT_SERVICE_NS["hdd"])
        return p, (1 - p) * MEMORY_ACCESS_NS + p * service, service

    def report_due(self) -> bool:
        if not self.report_every or self.clock.now < self.next_report:
            return False
        self.next_report = (self.clock.now // self.report_every + 1) * self.report_every
        return True

    def kernel_process(self) -> Process | None:
        return next((p for p in self.procs if p.kind == KERNEL), None)
