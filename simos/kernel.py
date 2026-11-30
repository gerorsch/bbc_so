"""Núcleo do SimOS: monta o hardware simulado e os subsistemas sobre ele.

    Kernel
     ├── discos físicos (HDD/SSD)            simos/hw
     ├── volume (disco único ou RAID)        simos/io/volume.py
     ├── gerente de E/S (fila + escalonador) simos/io/manager.py
     ├── sistema de arquivos                 simos/fs
     ├── segurança                           simos/security
     │     contas (/etc/passwd...), monitor de referência (ACL), auditoria, antivírus
     ├── RAM física + gerência de memória    simos/hw/ram.py, simos/mem
     │     área reservada contígua, paginação por demanda, swap e substituição
     └── processos (Etapa 5)                 simos/proc, simos/clock.py
           tabela de processos, threads, escalonador Prioridade + Round-Robin, mutex

A imagem salva em arquivo contém o estado de cada disco físico (geometria,
posição da cabeça, FTL do SSD, falhas) e o conteúdo bruto de cada um. O sistema
de arquivos não é salvo à parte: ele está dentro dos blocos dos discos e é
remontado (superbloco → bitmap → i-nodes → diretórios) ao carregar a imagem.

A RAM é volátil: processos e memória não vão para a imagem. Cada carga da imagem
é um boot — o núcleo é carregado na área reservada e o swap listado em /etc/fstab
é reativado (vazio).
"""

import json
import os
import struct
from dataclasses import asdict, dataclass

from .clock import Clock
from .fs.errors import CorruptImageError, FSError
from .fs.filesystem import FileSystem
from .fs.units import fmt_size
from .hw.base import PhysicalDisk
from .hw.hdd import HDD
from .hw.ssd import SSD
from .io.log import IOLog
from .io.manager import IOManager
from .io.scheduler import ALGORITHMS
from .io.volume import RAIDVolume, make_volume
from .mem.contiguous import normalize_fit
from .mem.manager import MemoryManager
from .mem.replacement import normalize as normalize_policy
from .mem.manager import OutOfMemoryError
from .proc.process import CRITICAL, KERNEL, KIND_ALIASES, Process, ProcessError, ProcessTable
from .proc.scheduler import Scheduler
from .proc.scheduler import normalize as normalize_cpu
from .proc.thread import Thread, parse_criticals, parse_syscalls
from .security.acl import AccessDenied
from .security.monitor import EncryptedContent
from .security.accounts import Accounts
from .security.antivirus import Antivirus
from .security.audit import AuditLog
from .security.install import install_base_system
from .security.monitor import ReferenceMonitor

IMAGE_MAGIC = b"SIMOSIMG"
IMAGE_VERSION = 1
MIN_BLOCK_SIZE, MAX_BLOCK_SIZE = 512, 64 * 1024
MAX_DISKS = 8
KB, MB = 1024, 1024 * 1024
MIN_PAGE, MAX_PAGE = 512, 64 * 1024


@dataclass
class HardwareConfig:
    block_size: int = 4096
    blocks: int = 64  # blocos por disco físico
    disk_type: str = "hdd"  # hdd | ssd
    disks: int = 1
    raid: str | None = None  # None | "0" | "1" | "4" | "5"
    blocks_per_track: int = 1  # HDD
    wear_leveling: bool = True  # SSD
    # Memória (Etapa 4)
    ram_reserved: int = 4 * MB  # área reservada (núcleo + processos críticos, contígua)
    ram_kernel: int = 1 * MB  # núcleo base do SO, no início da área reservada
    ram_virtual: int = 128 * KB  # área dinâmica (molduras da memória virtual)
    page_size: int = 4 * KB

    @property
    def frames(self) -> int:
        return self.ram_virtual // self.page_size

    def validate(self) -> None:
        bs = self.block_size
        if bs & (bs - 1) or not MIN_BLOCK_SIZE <= bs <= MAX_BLOCK_SIZE:
            raise FSError(f"tamanho de bloco inválido ({bs} B): use uma potência de 2 entre "
                          f"{MIN_BLOCK_SIZE} B e {MAX_BLOCK_SIZE // 1024} KB")
        if not 8 <= self.blocks <= 65536:
            raise FSError(f"número de blocos por disco inválido ({self.blocks}): use entre 8 e 65536")
        if self.disk_type not in ("hdd", "ssd"):
            raise FSError(f"tipo de disco inválido: '{self.disk_type}' (use hdd ou ssd)")
        if not 1 <= self.disks <= MAX_DISKS:
            raise FSError(f"quantidade de discos inválida ({self.disks}): use de 1 a {MAX_DISKS}")
        if self.raid is None and self.disks != 1:
            raise FSError("sem RAID a máquina usa 1 disco; para vários discos escolha --raid 0, 1, 4 ou 5")
        if self.raid is not None:
            need = RAIDVolume.MIN_DISKS.get(self.raid)
            if need is None:
                raise FSError(f"nível de RAID não suportado: {self.raid} (use 0, 1, 4 ou 5)")
            if self.disks < need:
                raise FSError(f"RAID {self.raid} exige ao menos {need} discos")
        if not 1 <= self.blocks_per_track <= self.blocks:
            raise FSError("blocos por trilha deve estar entre 1 e o número de blocos do disco")
        self.validate_memory()

    def validate_memory(self) -> None:
        ps = self.page_size
        if ps & (ps - 1) or not MIN_PAGE <= ps <= MAX_PAGE:
            raise FSError(f"tamanho de página inválido ({ps} B): use uma potência de 2 entre {MIN_PAGE} B e "
                          f"{MAX_PAGE // KB} KB")
        if self.ram_virtual % ps or not 4 <= self.ram_virtual // ps <= 4096:
            raise FSError(f"RAM dinâmica inválida ({fmt_size(self.ram_virtual)}): use um múltiplo da página "
                          f"({fmt_size(ps)}) com 4 a 4096 molduras")
        if self.ram_reserved % KB or not 64 * KB <= self.ram_reserved <= 64 * MB:
            raise FSError(f"área reservada inválida ({fmt_size(self.ram_reserved)}): use de 64 KB a 64 MB, "
                          "em KB inteiros")
        if self.ram_kernel % KB or not 4 * KB <= self.ram_kernel < self.ram_reserved:
            raise FSError(f"núcleo base inválido ({fmt_size(self.ram_kernel)}): de 4 KB até menos que a área "
                          f"reservada ({fmt_size(self.ram_reserved)})")

    def new_disk(self, index: int) -> PhysicalDisk:
        if self.disk_type == "ssd":
            return SSD(index, self.blocks, self.block_size, wear_leveling=self.wear_leveling)
        return HDD(index, self.blocks, self.block_size, self.blocks_per_track)


class Kernel:
    def __init__(self, config: HardwareConfig, disks: list[PhysicalDisk], sched: str = "sstf"):
        self.config = config
        self.log = IOLog()
        self.disks = disks
        for d in disks:
            d.log = self.log
        self.volume = make_volume(config.raid, disks, self.log)
        self.io = IOManager(disks, self.log, sched)
        self.fs: FileSystem | None = None
        self.fs_error = ""
        self.accounts: Accounts | None = None
        self.audit: AuditLog | None = None
        self.monitor: ReferenceMonitor | None = None
        self.antivirus: Antivirus | None = None
        self.clock = Clock()
        self.procs = ProcessTable()
        self.memory: MemoryManager | None = None
        self.scheduler: Scheduler | None = None
        self.boot_log: list[str] = []

    # ================================================================ criação
    @classmethod
    def create(cls, config: HardwareConfig, strategy: str, sched: str = "sstf",
               install: bool = True, root_password: str = "root") -> "Kernel":
        """Monta o hardware novo, formata o volume e instala o sistema base (contas, logs...)."""
        config.validate()
        k = cls(config, [config.new_disk(i) for i in range(config.disks)], sched)
        k.fs = FileSystem.mkfs(k.volume, strategy)
        if install:
            install_base_system(k.fs, root_password)
        k._attach_security()
        k.boot()
        return k

    def mount(self, mem_settings: dict | None = None, boot: bool = True, cpu_settings: dict | None = None) -> None:
        """Monta o sistema de arquivos e dá o boot; as leituras da montagem não entram no relatório.

        Com boot=False (remontagem depois de reconstruir um disco) a memória e os processos ficam.
        """
        try:
            self.fs = FileSystem.mount(self.volume)
            self.fs_error = ""
            self._attach_security()
        except FSError as e:
            self.fs = None
            self.fs_error = f"sistema de arquivos indisponível: {e}"
        if boot or self.memory is None:
            self.boot(**(mem_settings or {}))
            if cpu_settings:
                try:
                    self.scheduler.configure(**cpu_settings)
                except ValueError:
                    pass
        else:
            self.memory.fs = self.fs
        self.log.drain()

    def boot(self, policy: str = "lru", fit: str = "first") -> None:
        """Liga a RAM: núcleo na área reservada, tabela de processos vazia, swap do /etc/fstab."""
        self.clock = Clock()
        self.procs = ProcessTable()
        self.memory = MemoryManager(self.config, self.clock, self.procs, self.fs, policy, fit)
        base = Process(0, "Núcleo Base do SO", KERNEL, 0, "root", self.config.ram_kernel, 0, state="residente")
        self.procs.procs[0] = base
        self.memory.load_kernel(base)
        self.boot_log = self.memory.boot_swap() if self.fs is not None else []
        self.scheduler = Scheduler(self.clock, executor=self._execute_instruction, io_handler=self._syscall_io,
                                   on_exit=self.exit_process, on_abort=self._aborted)

    def _attach_security(self) -> None:
        self.accounts = Accounts(self.fs)
        self.accounts.load()
        self.audit = AuditLog(self.fs)
        self.monitor = ReferenceMonitor(self.fs, self.accounts, self.audit)
        self.antivirus = Antivirus(self.fs, self.audit, self.monitor)

    def flush_alerts(self) -> list[str]:
        """Leva para o log de auditoria os alertas de integridade gerados pelas leituras."""
        if self.fs is None or not self.fs.dev.alerts:
            return []
        alerts, self.fs.dev.alerts = self.fs.dev.alerts, []
        for msg in alerts:
            self.audit.record("INTEGRIDADE", msg)
        return alerts

    # ================================================================ processos (Etapa 4)
    def spawn(self, name: str, kind: str, size: int, cred, program: tuple[int, str, int] | None = None,
              burst: int | None = None, priority: int | None = None, threads: int = 1,
              syscalls: str | None = None, criticals: str | None = None, arrival: int = 0,
              refs: list[int] | None = None) -> Process:
        """Cria o processo e sua memória: crítico → área reservada; normal → tabela de páginas.

        Com burst, o processo também ganha threads e entra no escalonador (Etapa 5).
        """
        sched = None
        if burst is not None:
            sched = self._thread_profile(burst, priority, threads, syscalls, criticals, arrival, kind)
        kind = KIND_ALIASES.get(kind.lower())
        if kind is None:
            raise ProcessError("tipo de processo inválido (use critical ou normal)")
        if kind == CRITICAL and program is not None:
            raise ProcessError("processos críticos não usam --program: são carregados inteiros na área reservada")
        total = size + (program[2] if program else 0)
        before = self.procs.next_pid
        proc = self.procs.new(name, kind, cred.uid, cred.name, total, self.clock.now,
                              program[1] if program else None)
        try:
            if kind == CRITICAL:
                self.memory.create_critical(proc, size)
            else:
                self.memory.create_paged(proc, size, program)
        except BaseException:
            self.procs.remove(proc.pid)
            self.procs.next_pid = before
            raise
        if sched is not None:
            calls, rand, crits, prio = sched
            proc.burst, proc.priority = burst, prio
            proc.state = "NOVO"
            seed = proc.pid * 7919
            ths = [Thread(proc, i + 1, burst, prio, self.clock.now + arrival,
                          [type(c)(c.kind, c.at, c.duration, c.file) for c in calls],
                          type(rand)(rand.probability, rand.max_events) if rand else None,
                          [type(c)(c.mutex, c.at, c.length) for c in crits], refs, seed + i * 104729)
                   for i in range(threads)]
            self.scheduler.add_process(proc, ths)
        if kind == CRITICAL and self.audit is not None:
            r = proc.region
            self.audit.record("PROCESSO", f"processo crítico {proc.label} criado por {cred.label} na área "
                                          f"reservada [0x{r.start:06X}, 0x{r.end:06X})")
        return proc

    def _thread_profile(self, burst, priority, threads, syscalls, criticals, arrival, kind):
        if burst <= 0:
            raise ProcessError("o burst deve ser maior que zero")
        if not 1 <= threads <= 8:
            raise ProcessError("um processo pode ter de 1 a 8 threads")
        if arrival < 0:
            raise ProcessError("a chegada não pode ser negativa")
        prio = priority if priority is not None else (0 if KIND_ALIASES.get(kind.lower()) == CRITICAL else 1)
        if not 0 <= prio <= 9:
            raise ProcessError("a prioridade vai de 0 (mais alta) a 9")
        calls, rand = parse_syscalls(syscalls)
        crits = parse_criticals(criticals)
        for c in calls:
            if c.at >= burst:
                raise ProcessError(f"syscall em t={c.at}ms fica fora do burst de {burst}ms")
        for c in crits:
            if c.at + c.length > burst:
                raise ProcessError(f"região crítica '{c.mutex}' ({c.at}+{c.length} ms) ultrapassa o burst de {burst}ms")
        return calls, rand, crits, prio

    def exit_process(self, proc: Process) -> None:
        """Fim normal (exit): a memória é devolvida; o PCB fica para as métricas."""
        if proc.region is not None or proc.space is not None:
            self.memory.release(proc)
        proc.space = proc.region = None

    def _aborted(self, proc: Process, reason: str) -> None:
        """O escalonador encerrou o processo (SIGSEGV, OOM, deadlock): libera a memória, mantém o PCB."""
        self.exit_process(proc)
        if self.audit is not None:
            self.audit.record("PROCESSO", f"{proc.label} de {proc.user} encerrado: {reason}")

    def _execute_instruction(self, t):
        """Uma instrução da thread: uma referência à memória virtual (avança o relógio em 1 ms)."""
        proc, mm = t.proc, self.memory
        page = None
        try:
            if proc.region is not None:
                result = mm.access(proc, t.rng_mem.randrange(proc.region.size), "r")
            else:
                n = len(proc.space.pages)
                page = t.next_page(n)
                e = proc.space.pages[page] if page < n else None
                offset = t.rng_mem.randrange(e.used) if e and e.used else 0
                if e is not None and "x" in e.prot:
                    op = "x"
                else:
                    op = "w" if t.rng_mem.random() < 0.3 else "r"
                data = f"{proc.name}/{t.name}@{self.clock.now + 1}ms".encode() if op == "w" else None
                result = mm.access(proc, page * mm.page_size + offset, op, data)
        except OutOfMemoryError as e:
            self.scheduler.abort(proc, f"OOM — {e}")
            return {"page": page, "result": None, "error": str(e)}
        except FSError as e:  # ex.: página do swap adulterada
            self.scheduler.abort(proc, f"SIGBUS — {e}")
            return {"page": page, "result": None, "error": str(e)}
        if result.violation:
            self.scheduler.abort(proc, f"SIGSEGV — {result.violation}")
        elif result.fault:
            t.faults += 1
        return {"page": page, "result": result, "error": None}

    def _syscall_io(self, t, sc):
        """read_disk/write_disk sobre um arquivo: E/S real, com as credenciais do dono do processo."""
        if self.monitor is None or self.fs is None:
            return False, "sistema de arquivos indisponível"
        try:
            cred = self.accounts.credentials(t.proc.user)
        except FSError:
            return False, f"o usuário '{t.proc.user}' não existe mais"
        try:
            if sc.kind == "read_disk":
                try:
                    data = self.monitor.read(cred, sc.file, 0)
                except EncryptedContent as e:
                    data = e.blob
                return True, f"{len(data)} bytes lidos de '{sc.file}'"
            line = f"t={self.clock.now}ms {t.label} ({t.proc.name}) gravou\n".encode()
            if self.fs.exists(sc.file):
                self.monitor.write(cred, sc.file, 0, line, append=True)
            else:
                self.monitor.create(cred, sc.file, 0, line)
            return True, f"{len(line)} bytes gravados em '{sc.file}'"
        except AccessDenied as e:
            return False, f"EACCES ({e})"
        except FSError as e:
            return False, str(e)

    def kill(self, proc: Process, reason: str | None = None) -> dict:
        if proc.kind == KERNEL:
            raise ProcessError("o núcleo base do SO não pode ser encerrado")
        if proc.threads and self.scheduler is not None:
            self.scheduler.forget(proc, reason or "encerrado (terminate_process)")
        if proc.region is None and proc.space is None:  # já tinha terminado: só sai da tabela
            self.procs.procs.pop(proc.pid, None)
            return {"frames": 0, "slots": 0}
        freed = self.memory.release(proc)
        self.procs.remove(proc.pid)
        proc.state = "ENCERRADO" if proc.threads else "encerrado"
        if reason and self.audit is not None:
            self.audit.record("PROCESSO", f"{proc.label} de {proc.user} encerrado: {reason}")
        return freed

    def access(self, proc: Process, vaddr: int, op: str = "r", data: bytes | None = None):
        """Referência à memória feita pelo processo; violação (SIGSEGV) encerra o processo."""
        result = self.memory.access(proc, vaddr, op, data)
        if result.violation:
            self.kill(proc, f"SIGSEGV — {result.violation}")
            result.killed = True
        return result

    def mem_settings(self) -> dict:
        m = self.memory
        return {"policy": m.policy.key, "fit": m.fit} if m else {}

    def cpu_settings(self) -> dict:
        s = self.scheduler
        return {"algorithm": s.algorithm, "quantum": s.quantum, "aging": s.aging} if s else {}

    @property
    def io_label(self) -> str:
        return ALGORITHMS[self.io.algorithm]

    @property
    def raid(self) -> RAIDVolume | None:
        return self.volume if isinstance(self.volume, RAIDVolume) else None

    def replace_disk(self, index: int) -> int:
        """Troca um disco falho do RAID por um novo e reconstrói seu conteúdo."""
        raid = self.raid
        if raid is None:
            raise FSError("não há RAID: não existe redundância para reconstruir o disco")
        new = self.config.new_disk(index)
        new.log = self.log
        rebuilt = raid.rebuild(index, new)
        self.disks[index] = new
        self.io.disks = self.disks
        if self.fs is None:
            self.mount(boot=False)
        return rebuilt

    # ================================================================ imagem em arquivo
    def save(self, path: str) -> None:
        header = {
            "version": IMAGE_VERSION,
            "config": asdict(self.config),
            "sched": self.io.algorithm,
            "mem": self.mem_settings(),
            "cpu": self.cpu_settings(),
            "disks": [d.state() for d in self.disks],
        }
        raw_header = json.dumps(header).encode()
        tmp = f"{path}.tmp"
        with open(tmp, "wb") as f:
            f.write(IMAGE_MAGIC)
            f.write(struct.pack("<I", len(raw_header)))
            f.write(raw_header)
            for d in self.disks:
                f.write(d.raw())
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: str) -> "Kernel":
        with open(path, "rb") as f:
            raw = f.read()
        if raw[:8] != IMAGE_MAGIC:
            raise CorruptImageError(f"'{path}' não é uma imagem de máquina do SimOS (versão atual)")
        (n,) = struct.unpack_from("<I", raw, 8)
        try:
            header = json.loads(raw[12:12 + n])
        except ValueError as e:
            raise CorruptImageError(f"cabeçalho da imagem corrompido: {e}") from None
        if header.get("version") != IMAGE_VERSION:
            raise CorruptImageError("versão de imagem não suportada")
        config = HardwareConfig(**header["config"])
        disks, offset = [], 12 + n
        for i, st in enumerate(header["disks"]):
            kind = {"HDD": HDD, "SSD": SSD}[st["kind"]]
            size = kind.raw_size(st)
            disks.append(kind.from_state(i, st, raw[offset:offset + size]))
            offset += size
        k = cls(config, disks, header["sched"])
        mem = header.get("mem") or {}
        try:
            settings = {"policy": normalize_policy(mem.get("policy", "lru")), "fit": normalize_fit(mem.get("fit", "first"))}
        except ValueError:
            settings = {}
        cpu = header.get("cpu") or {}
        try:
            cpu_settings = {"algorithm": normalize_cpu(cpu.get("algorithm", "priority_rr")),
                            "quantum": int(cpu.get("quantum", 2)), "aging": int(cpu.get("aging", 0))}
        except (ValueError, TypeError):
            cpu_settings = {}
        k.mount(settings, cpu_settings=cpu_settings)
        return k
