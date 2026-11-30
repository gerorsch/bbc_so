"""Comandos do shell para processos e gerência de memória (Etapa 4)."""

import re

from rich.text import Text

from ..cli import UsageError, parse_args, parse_int
from ..fs.errors import FSError
from ..fs.units import compress_runs, fmt_size, parse_size
from ..proc.process import CRITICAL, KERNEL, KIND_ALIASES, ProcessError
from ..security.acl import PrivilegeError
from . import render as mem_render
from .contiguous import FITS, normalize_fit
from .replacement import POLICIES, SIM_POLICIES, normalize, simulate

# Mini conjunto de instruções aceito pelo execute_step: <OPERAÇÃO> <endereço> [valor]
INSTRUCTIONS = {
    "LOAD_DATA": "r", "LOAD": "r", "READ": "r", "LER": "r",
    "STORE_DATA": "w", "STORE": "w", "WRITE": "w", "GRAVAR": "w",
    "FETCH": "x", "EXEC": "x", "JUMP": "x", "CALL": "x",
}
_PAGE_RE = re.compile(r"(?:p[aá]g(?:ina)?|page)\s*(\d+)(?:\s*(?:\+|offset|deslocamento)\s*(0x[0-9a-f]+|\d+))?",
                      re.IGNORECASE)
_ADDR_RE = re.compile(r"(0x[0-9a-f]+|\d+)", re.IGNORECASE)
MAX_REFS = 512


class ProcessAccessDenied(PrivilegeError):
    """Operação sobre processo de outro usuário."""

    def __init__(self, message: str, operation: str, cred):
        FSError.__init__(self, message)
        self.operation = operation
        self.cred = cred


def _int(text: str) -> int:
    try:
        return int(text, 0)
    except ValueError:
        raise UsageError(f"número inválido: '{text}'") from None


def parse_location(text: str, page_size: int) -> tuple[int, str]:
    """'Página 2', 'pagina 2 + 100', 'page 1 offset 0x10' ou '0x2004' → (endereço lógico, resto do texto)."""
    text = text.strip()
    m = _PAGE_RE.match(text)
    if m:
        return int(m.group(1)) * page_size + (_int(m.group(2)) if m.group(2) else 0), text[m.end():]
    m = _ADDR_RE.match(text)
    if m:
        return _int(m.group(1)), text[m.end():]
    raise UsageError(f"endereço inválido: '{text}' (use 'Página N [+ deslocamento]' ou 0x1A2B)")


def parse_instruction(text: str, page_size: int) -> tuple[str, str, int, bytes | None]:
    parts = text.strip().split(None, 1)
    if not parts:
        raise UsageError("instrução vazia")
    name = parts[0].upper()
    if name not in INSTRUCTIONS:
        raise UsageError(f"instrução desconhecida: '{parts[0]}' (use LOAD_DATA, STORE_DATA ou FETCH)")
    vaddr, rest = parse_location(parts[1] if len(parts) > 1 else "", page_size)
    value = rest.strip()
    for prefix in ("valor", "value", "="):
        if value.lower().startswith(prefix):
            value = value[len(prefix):].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return name, INSTRUCTIONS[name], vaddr, value.encode() if value else None


def parse_refs(text: str) -> list[int]:
    """'7 0 1 2', '7,0,1,2' ou '0-7' → lista de páginas."""
    refs: list[int] = []
    for tok in re.split(r"[\s,;]+", text.strip()):
        if not tok:
            continue
        m = re.fullmatch(r"(\d+)-(\d+)", tok)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            refs.extend(range(a, b + 1) if a <= b else range(a, b - 1, -1))
        elif tok.isdigit():
            refs.append(int(tok))
        else:
            raise UsageError(f"referência inválida: '{tok}' (use números de página, ex.: 0 1 2 0 3 ou 0-7)")
    if not refs:
        raise UsageError("informe ao menos uma referência")
    if len(refs) > MAX_REFS:
        raise UsageError(f"no máximo {MAX_REFS} referências por vez")
    return refs


class MemoryCommands:
    # ================================================================ auxiliares
    @property
    def mm(self):
        return self.kernel.memory

    def _process(self, opts: dict, pos: list[str], usage: str):
        ref = opts.get("--process") or opts.get("--name") or opts.get("--pid") or (pos[0] if pos else None)
        if ref is None:
            raise UsageError(usage)
        proc = self.kernel.procs.get(ref)
        if proc.region is None and proc.space is None and proc.kind != KERNEL and not usage.startswith("terminate"):
            raise ProcessError(f"{proc.label} já terminou ({proc.state}): não tem mais memória")
        return proc

    def _own(self, proc, action: str) -> None:
        """Só o dono do processo ou o root (MODO_KERNEL) pode inspecioná-lo ou controlá-lo."""
        cred = self.cred
        if cred.is_root or proc.uid == cred.uid:
            return
        if self.kernel.audit is not None:
            self.kernel.audit.record("PROCESSO", f"NEGADO {action} {proc.label} (dono {proc.user}) para "
                                                 f"{cred.label}")
        raise ProcessAccessDenied(f"o processo {proc.label} pertence a '{proc.user}': só o dono ou o root pode "
                                  f"{action}", action, cred)

    # ================================================================ processos
    def do_create_process(self, arg):
        _, opts, pos = parse_args(
            arg, options={"--name", "--size", "--type", "--program", "--burst", "--priority", "--syscall",
                          "--threads", "--critical", "--arrival", "--refs"},
            aliases={"-n": "--name", "-s": "--size", "-t": "--type", "-p": "--program", "-b": "--burst",
                     "--mutex": "--critical"})
        usage = ("create_process --name N [--burst 8ms --priority 1 --syscall \"read_disk at 3ms (duration: 4ms)\" "
                 "--threads 2 --critical \"Mutex at 1ms for 2ms\"] [--size 10KB] [--type normal|critical] "
                 "[--program /bin/x]")
        burst = None
        if "--burst" in opts:
            from ..proc.commands import parse_ms
            burst = parse_ms(opts["--burst"], "--burst")
            if "--size" not in opts and "--program" not in opts:
                opts["--size"] = "256KB" if KIND_ALIASES.get(opts.get("--type", "normal").lower()) == CRITICAL else "32KB"
        elif any(k in opts for k in ("--priority", "--syscall", "--threads", "--critical", "--arrival", "--refs")):
            raise UsageError("--priority, --syscall, --threads, --critical, --arrival e --refs exigem --burst")
        name = opts.get("--name") or (pos[0] if pos else None)
        if not name:
            raise UsageError(usage)
        kind = KIND_ALIASES.get(opts.get("--type", "normal").lower())
        if kind is None:
            raise UsageError("--type deve ser normal ou critical")
        if "--size" not in opts and "--program" not in opts:
            raise UsageError(usage)
        size = parse_size(opts["--size"]) if "--size" in opts else 0
        cred = self.cred
        if kind == CRITICAL:
            self.mon.require_root(cred, "create_process --type critical")
        program = None
        if "--program" in opts:
            node, content = self.mon.load_program(cred, opts["--program"], self.cwd)
            path = self.fs.path_of(node)
            found = self.kernel.antivirus.scan_content(content)
            if found:
                self.kernel.audit.record("ANTIVIRUS", f"carga de '{path}' como processo BLOQUEADA "
                                                      f"({', '.join(found)}) para {cred.label}")
                self.console.print(Text(f"[BLOQUEADO] antivírus em tempo real: '{path}' contém a assinatura "
                                        f"{', '.join(found)}. O processo não foi criado.", style="bold red"))
                return
            if not content:
                raise FSError(f"'{path}' está vazio: não há código para carregar")
            program = (node.id, path, len(content))
        sched = {}
        if burst is not None:
            from ..proc.commands import parse_ms
            sched = dict(burst=burst,
                         priority=parse_int(opts["--priority"], "--priority") if "--priority" in opts else None,
                         threads=parse_int(opts.get("--threads", "1"), "--threads"),
                         syscalls=opts.get("--syscall"), criticals=opts.get("--critical"),
                         arrival=parse_ms(opts.get("--arrival", "0"), "--arrival"),
                         refs=parse_refs(opts["--refs"]) if "--refs" in opts else None)
        proc = self.kernel.spawn(name, kind, size, cred, program, **sched)
        if burst is not None:
            from ..proc import render as proc_render
            self.console.print(proc_render.render_created(proc, self.kernel))
        elif proc.region is not None:
            self.console.print(mem_render.render_critical_created(proc, self.mm.fit))
        else:
            self.console.print(mem_render.render_paged_created(proc, self.mm))

    def do_terminate_process(self, arg):
        _, opts, pos = parse_args(arg, options={"--name", "--pid", "--process"})
        proc = self._process(opts, pos, "terminate_process --name N | --pid P")
        self._own(proc, "encerrar o processo")
        if proc.kind == KERNEL:
            raise ProcessError("o núcleo base do SO não pode ser encerrado")
        reason = f"terminate_process por {self.cred.label}" if proc.kind == CRITICAL else None
        freed = self.kernel.kill(proc, reason)
        self.console.print(mem_render.render_terminated(proc, freed))

    def do_kill(self, arg):
        self.do_terminate_process(arg)

    def do_ps(self, arg):
        self.console.print(mem_render.render_ps(self.kernel))

    # ================================================================ estado da memória
    def do_memory_status(self, arg):
        flags, _, pos = parse_args(arg, flags={"--reserved", "--virtual", "--swap"},
                                   aliases={"-r": "--reserved", "-v": "--virtual", "-s": "--swap"})
        if pos:
            raise UsageError("memory_status [--reserved | --virtual | --swap]")
        mm, c = self.mm, self.console
        show_all = not flags
        if show_all:
            for line in mem_render.render_boot(self.kernel)[:1]:
                c.print(line)
            c.print()
        if show_all or "--reserved" in flags:
            c.print(mem_render.render_reserved(mm))
            c.print()
        if show_all or "--virtual" in flags:
            c.print(mem_render.render_virtual(mm))
            c.print()
        if "--swap" in flags:
            c.print(mem_render.render_swap(mm))

    def do_memory_compact(self, arg):
        flags, _, pos = parse_args(arg, flags={"--reserved"}, aliases={"-r": "--reserved"})
        if pos:
            raise UsageError("memory_compact [--reserved]")
        relocs = self.mm.compact_reserved()
        if self.kernel.audit is not None and relocs:
            self.kernel.audit.record("MEMORIA", f"compactação da área reservada por {self.cred.label}: "
                                                f"{len(relocs)} bloco(s) realocado(s)")
        self.console.print(mem_render.render_compaction(relocs, self.mm))

    def do_mem_report(self, arg):
        _, opts, pos = parse_args(arg, options={"--every"}, aliases={"-e": "--every"})
        mm = self.mm
        if pos and pos[0] == "off":
            mm.report_every = 0
            self._ok("relatório periódico de memória: desligado")
            return
        if "--every" in opts:
            every = parse_int(opts["--every"], "--every")
            if every <= 0:
                raise UsageError("--every deve ser maior que zero (ms)")
            mm.report_every = every
            mm.next_report = (self.kernel.clock.now // every + 1) * every
            self._ok(f"relatório periódico de memória: a cada {every} ms do relógio do sistema")
            return
        self.console.print(mem_render.render_mem_report(mm))

    # ================================================================ tradução e acesso
    def do_translate_address(self, arg):
        _, opts, pos = parse_args(arg, options={"--process", "--page", "--offset", "--address", "--name", "--pid"},
                                  aliases={"-p": "--process", "-a": "--address"})
        proc = self._process(opts, pos, "translate_address --process P --page N [--offset O] | --address 0x1A2B")
        self._own(proc, "inspecionar a memória do processo")
        mm = self.mm
        if "--address" in opts:
            vaddr = _int(opts["--address"])
        elif "--page" in opts:
            if proc.region is not None:
                raise UsageError(f"{proc.label} é crítico (contíguo, sem páginas): use --address <deslocamento>")
            vaddr = _int(opts["--page"]) * mm.page_size + _int(opts.get("--offset", "0"))
        else:
            raise UsageError("informe --page N [--offset O] ou --address A")
        if proc.region is not None:
            if not 0 <= vaddr < proc.region.size:
                raise ProcessError(f"deslocamento 0x{vaddr:X} além do registro limite ({proc.region.size} B) "
                                   f"de {proc.label}")
        else:
            n = len(proc.space.pages)
            if not 0 <= vaddr < n * mm.page_size:
                raise ProcessError(f"endereço 0x{vaddr:X} fora do espaço de endereçamento de {proc.label} "
                                   f"(páginas 0–{n - 1})")
        result = mm.access(proc, vaddr, "t")
        self.console.print(mem_render.render_translation(result, mm))

    def do_execute_step(self, arg):
        _, opts, pos = parse_args(arg, options={"--process", "--instruction", "--value", "--name", "--pid"},
                                  aliases={"-p": "--process", "-i": "--instruction", "-v": "--value"})
        proc = self._process(opts, pos, 'execute_step --process P --instruction "LOAD_DATA Página 2"')
        self._own(proc, "executar instruções no processo")
        text = opts.get("--instruction") or (" ".join(pos[1:]) if len(pos) > 1 else None)
        if not text:
            raise UsageError('informe --instruction "LOAD_DATA Página 2" | "STORE_DATA Página 1 texto" | '
                             '"FETCH 0x0"')
        name, op, vaddr, value = parse_instruction(text, self.mm.page_size)
        if "--value" in opts:
            value = opts["--value"].encode()
        if op == "w" and value is None:
            value = f"{proc.name}@{self.kernel.clock.now + 1}ms".encode()
        result = self.kernel.access(proc, vaddr, op, value)
        self.console.print(mem_render.render_access(result, self.mm, text.strip()))

    def do_access_pages(self, arg):
        flags, opts, pos = parse_args(arg, flags={"--write"}, options={"--process", "--pages", "--name", "--pid"},
                                      aliases={"-p": "--process", "-w": "--write"})
        proc = self._process(opts, pos, 'access_pages --process P --pages "0 1 2 0 3" [--write]')
        self._own(proc, "executar instruções no processo")
        if proc.region is not None:
            raise ProcessError(f"{proc.label} é crítico (contíguo): não usa páginas")
        named = any(k in opts for k in ("--process", "--name", "--pid"))
        refs = parse_refs(" ".join([opts.get("--pages", ""), *(pos if named else pos[1:])]))
        op = "w" if "--write" in flags else "r"
        results = []
        for page in refs:
            data = f"{proc.name}:p{page}@{self.kernel.clock.now + 1}ms".encode() if op == "w" else None
            r = self.kernel.access(proc, page * self.mm.page_size, op, data)
            results.append(r)
            if r.killed:
                break
        self.console.print(mem_render.render_refs(proc, results, self.mm, op))
        if results and results[-1].killed:
            self.console.print(Text(f"{proc.label} encerrado (SIGSEGV).", style="bold red"))

    def do_page_table(self, arg):
        _, opts, pos = parse_args(arg, options={"--process", "--name", "--pid"}, aliases={"-p": "--process"})
        proc = self._process(opts, pos, "page_table --process P")
        self._own(proc, "inspecionar a memória do processo")
        if proc.region is not None:
            r = proc.region
            self.console.print(Text(f"{proc.label} é {proc.kind}: sem tabela de páginas — região contígua "
                                    f"[0x{r.start:06X}, 0x{r.end:06X}) traduzida por base/limite", style="bold"))
            return
        self.console.print(mem_render.render_page_table(proc, self.mm))

    # ================================================================ algoritmos
    def do_page_simulate(self, arg):
        flags, opts, pos = parse_args(arg, flags={"--all"}, options={"--alg", "--frames"},
                                      aliases={"-a": "--alg", "-f": "--frames"})
        if not pos:
            raise UsageError("page_simulate [--alg fifo|lru|clock|opt | --all] [--frames 3 | --frames 3,4] r1 r2 ...")
        refs = parse_refs(" ".join(pos))
        frames = [parse_int(x, "--frames") for x in opts.get("--frames", "3").split(",") if x.strip()]
        if any(not 1 <= f <= 64 for f in frames):
            raise UsageError("--frames deve estar entre 1 e 64")
        try:
            if "--all" in flags:
                algs = list(SIM_POLICIES)
            else:
                algs = [normalize(a, simulator=True) for a in opts.get("--alg", self.kernel.memory.policy.key
                                                                       if self.kernel.memory else "lru").split(",")]
        except ValueError as e:
            raise UsageError(str(e)) from None
        results = [simulate(a, refs, f) for a in algs for f in frames]
        for r in results:
            self.console.print(mem_render.render_simulation(r))
            self.console.print()
        if len(results) > 1:
            self.console.print(mem_render.render_sim_compare(results))
            fifo = [r for r in results if r.algorithm == "fifo"]
            if len(fifo) > 1:
                fifo.sort(key=lambda r: r.frames)
                for a, b in zip(fifo, fifo[1:]):
                    if b.total_faults > a.total_faults:
                        self.console.print(Text(f"Anomalia de Belady: com o FIFO, {b.frames} molduras geraram "
                                                f"{b.total_faults} faltas e {a.frames} molduras, {a.total_faults} — "
                                                "mais memória, mais faltas.", style="bold yellow"))

    def do_mem_policy(self, arg):
        _, _, pos = parse_args(arg)
        if pos:
            self.mon.require_root(self.cred, "mem_policy")
            try:
                self.mm.set_policy(normalize(pos[0]))
            except ValueError as e:
                raise UsageError(str(e)) from None
        self._ok(f"algoritmo de substituição de páginas: {self.mm.policy.label} "
                 f"(disponíveis: {', '.join(POLICIES)})")

    def do_mem_fit(self, arg):
        _, _, pos = parse_args(arg)
        if pos:
            self.mon.require_root(self.cred, "mem_fit")
            try:
                self.mm.fit = normalize_fit(pos[0])
            except ValueError as e:
                raise UsageError(str(e)) from None
        self._ok(f"alocação contígua da área reservada: {FITS[self.mm.fit]} (disponíveis: first, best, worst)")

    # ================================================================ swap e boot
    def do_swapon(self, arg):
        _, opts, pos = parse_args(arg, options={"--size", "--file"}, aliases={"-s": "--size", "-f": "--file"})
        if pos:
            raise UsageError("swapon [--size 64KB] [--file /swapfile]")
        size = parse_size(opts["--size"]) if "--size" in opts else None
        info = self.mm.swapon(opts.get("--file", "/swapfile"), size)
        area = info["area"]
        node = self.fs.inodes[area.inode_id]
        _, data = self.fs.blocks_of(node)
        verb = "criado e ativado" if info["created"] else "ativado"
        self.console.print(Text(f"Swap {verb}: {area.path} — {area.slots} páginas de {fmt_size(self.mm.page_size)} "
                                f"({fmt_size(node.size)} no disco, blocos {compress_runs(data)}; slot 0 = "
                                "cabeçalho)", style="bold green"))
        self.console.print(Text("Arquivo root:root 600, protegido contra escrita/remoção enquanto ativo; páginas "
                                "cifradas com chave efêmera (só na RAM) e HMAC; registrado em /etc/fstab.",
                                style="dim"))

    def do_swapoff(self, arg):
        info = self.mm.swapoff()
        self.console.print(Text(f"Swap desativado: {info['path']} | {info['restored']} página(s) trazida(s) de "
                                "volta para a RAM | removido de /etc/fstab", style="bold green"))

    def do_reboot(self, arg):
        from ..kernel import Kernel  # evita import circular
        _, opts, pos = parse_args(arg, options={"--reserved", "--virtual", "--page-size", "--kernel-size"})
        if pos:
            raise UsageError("reboot [--reserved 4MB] [--virtual 128KB] [--page-size 4KB] [--kernel-size 1MB]")
        cfg = self.kernel.config
        old = (cfg.ram_reserved, cfg.ram_virtual, cfg.page_size, cfg.ram_kernel)
        for opt, field in (("--reserved", "ram_reserved"), ("--virtual", "ram_virtual"),
                           ("--page-size", "page_size"), ("--kernel-size", "ram_kernel")):
            if opt in opts:
                setattr(cfg, field, parse_size(opts[opt]))
        try:
            cfg.validate_memory()
        except FSError:
            cfg.ram_reserved, cfg.ram_virtual, cfg.page_size, cfg.ram_kernel = old
            raise
        killed = len(self.kernel.procs) - 1
        self.kernel.io.dispatch()
        self.kernel.save(self.image_path)
        self.kernel = Kernel.load(self.image_path)
        self.session = self.root_credentials()
        self.console.print(Text(f"[REBOOT] máquina reiniciada: {killed} processo(s) e todo o conteúdo da RAM "
                                "perdidos (memória volátil); discos preservados.", style="bold yellow"))
        for line in mem_render.render_boot(self.kernel):
            self.console.print(line)

