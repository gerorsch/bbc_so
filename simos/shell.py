"""Shell interativo do SimOS (espaço do usuário).

Cada comando roda com as credenciais da sessão: os acessos a arquivos passam pelo
monitor de referência (ACL) e as operações privilegiadas exigem MODO_KERNEL (root).
"""

import cmd
import hashlib
import io
import sys

from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from .cli import UsageError, generate_content, parse_args, parse_int, read_secret
from .fs import render
from .fs.diagnostics import analyze
from .fs.errors import FSError
from .fs.filesystem import ROOT_ID
from .fs.units import compress_runs, fmt_size, parse_size, plural
from .hw.hdd import DOWN, UP
from .hw.ssd import SSD
from .io import render as io_render
from .io.scheduler import ALGORITHMS, normalize, schedule
from .kernel import HardwareConfig, Kernel
from .mem import render as mem_render
from .mem.commands import MemoryCommands
from .proc.commands import ProcessCommands
from .security import render as sec_render
from .security.acl import R, X, AccessDenied, Credentials, PrivilegeError
from .security.commands import SecurityCommands
from .security.crypto import HEADER_SIZE
from .security.monitor import EncryptedContent

CAT_LIMIT = 2048
TRACE_MODES = ("off", "resumo", "detalhado")

# Operações críticas: só em MODO_KERNEL (root ou via sudo).
PRIVILEGED = {
    "format", "defrag", "compact", "raid_fail", "raid_replace", "raid_check", "raid_test",
    "useradd", "userdel", "groupadd", "groupdel", "usermod", "chown",
    "antivirus_scan", "block_dump", "block_tamper",
    "memory_compact", "swapon", "swapoff", "reboot",
}
# Comandos aceitos sem usuário autenticado.
NO_LOGIN = {"login", "help", "exit", "quit", "EOF", "clear", "io_simulate", "page_simulate"}

HELP = [
    ("Sessão e usuários (Etapa 3)", [
        ("login [--user U] [--password P]", "autentica um usuário (senha conferida com o hash em /etc/shadow)"),
        ("logout | whoami | id [U] | users | groups [U]", "encerra a sessão / identidade, modo e grupos"),
        ("sudo [--password P] <comando>", "executa um comando em MODO_KERNEL (membros do grupo admin)"),
        ("passwd [U] [--password NOVA] [--old ATUAL]", "troca a senha (de outro usuário só o root)"),
        ("useradd <U> [--password P] [--group G] [--groups g1,g2] 🔒", "cadastra usuário e cria /home/U"),
        ("userdel <U> [--remove-home] | usermod <U> --add-group G | --remove-group G 🔒", "remove / altera grupos"),
        ("groupadd <G> | groupdel <G> 🔒", "cadastra / remove grupo"),
    ]),
    ("Permissões e proteção (Etapa 3)", [
        ("chmod <modo> <caminho>...", "altera rwx (octal 750 ou simbólico u+x,g-w); só dono ou root"),
        ("chown <U>[:<G>] <caminho>... 🔒", "altera dono e/ou grupo"),
        ("access_matrix [dir]", "matriz de acesso: direitos efetivos de cada usuário sobre cada objeto"),
        ("encrypt_file <arq> --key K | decrypt_file <arq> --key K", "criptografia em repouso do conteúdo"),
        ("antivirus_scan [caminho] [--repair] [--quarantine] [--all] 🔒",
         "integridade dos blocos (hash × registro oficial) e assinaturas maliciosas"),
        ("block_dump <bloco> [--physical] 🔒", "conteúdo bruto de um bloco (hex)"),
        ("block_tamper <bloco> [--text T] [--physical] 🔒", "ataque simulado: escreve direto no disco"),
        ("exec <arquivo>", "executa um roteiro guardado no sistema (exige r e x; antivírus em tempo real)"),
        ("audit_log [--tail N]", "log de auditoria /var/log/seguranca.log (root e grupo admin)"),
        ("sec_trace [on|off]", "mostra cada verificação de ACL feita pelos comandos"),
    ]),
    ("Processos e escalonamento (Etapa 5)", [
        ('create_process --name N --burst 8ms --priority 1 [--syscall "read_disk at 3ms (duration: 4ms)" | "random"]',
         "processo escalonável (NOVO → PRONTO); várias syscalls separadas por ';'"),
        ('   [--threads 2] [--critical "Buffer_Video at 1ms for 2ms"] [--arrival 5ms] [--refs "2 7 4"]',
         "threads, região crítica com mutex, chegada, cadeia de páginas"),
        ("run_simulation [--steps N] [--process P]", "executa N ms da CPU mostrando cada instrução e a RAM"),
        ("schedule [--algorithm Priority_RR|priority|rr|fcfs|sjf|srtf] [--quantum 2ms] [--aging N] [--steps N]",
         "roda até o fim: linha do tempo, Gantt e métricas (trocar a política 🔒)"),
        ("metrics | sched_status | mutex_status | proc_info --process P", "WT, TAT, trocas de contexto / filas"),
        ("sched_compare [--quantum Q]", "mesma carga com todos os algoritmos (FCFS, SJF, SRTF, RR...)"),
    ]),
    ("Processos e memória (Etapa 4)", [
        ("create_process --name N --size 10KB [--type normal|critical 🔒] [--program /bin/x]",
         "crítico: contíguo na área reservada | normal: paginado (tabela de páginas, alocação por demanda)"),
        ("terminate_process --name N | ps", "encerra (dono ou root) / lista processos e memória de cada um"),
        ("memory_status [--reserved | --virtual | --swap]", "mapa da RAM, ocupação, fragmentação interna/externa"),
        ("memory_compact --reserved 🔒", "compacta a área reservada (realoca os blocos contíguos)"),
        ("translate_address --process P --page N [--offset O] | --address A", "página lógica → moldura física"),
        ('execute_step --process P --instruction "LOAD_DATA Página 2"', "referência à memória (LOAD/STORE/FETCH)"),
        ('access_pages --process P --pages "0 1 2 0 3" [--write]', "cadeia de referências num processo real"),
        ("page_table --process P", "tabela de páginas (bits V, R, M, proteção, swap)"),
        ("page_simulate [--alg A | --all] [--frames 3,4] r1 r2 ...", "simula FIFO, LRU, Segunda Chance e Ótimo"),
        ("mem_policy [fifo|lru|clock] | mem_fit [first|best|worst]", "consulta/troca (🔒) as políticas"),
        ("mem_report [--every N | off]", "relatório de ocupação e fragmentação (periódico a cada N ms)"),
        ("swapon [--size 64KB] [--file F] 🔒 | swapoff 🔒", "ativa/desativa o arquivo de swap (cifrado)"),
        ("reboot [--reserved 4MB] [--virtual 128KB] [--page-size 4KB] 🔒", "reinicia: a RAM é volátil"),
    ]),
    ("Navegação", [
        ("pwd | cd [caminho]", "diretório atual / muda de diretório (exige x)"),
        ("ls [-l] [caminho]", "lista um diretório (exige r; -l mostra permissões e dono)"),
        ("tree [caminho]", "árvore de diretórios e arquivos"),
    ]),
    ("Arquivos (CRUD)", [
        ("mkdir [-p] <dir>...", "cria diretório(s)"),
        ("create <arq> [--size 10KB | --content \"txt\"] [--key K]", "cria arquivo (--key: já cifrado)"),
        ("cat [-a] <arq> [--key K]  |  read_file <arq> [--key K]", "lê o conteúdo (exige r)"),
        ("stat <caminho>", "i-node, permissões, dono e blocos físicos"),
        ("write | write_file | append <arq> <texto> | --size N [--key K]", "altera o conteúdo (exige w)"),
        ("mv <origem> <destino>", "renomeia ou move"),
        ("rm [-r] <caminho>... | rmdir <dir>...", "remove"),
    ]),
    ("Sistema de arquivos (Etapa 1)", [
        ("fs_status [--details]", "mapa do disco e relatório de fragmentação"),
        ("defrag 🔒", "compacta o disco"),
    ]),
    ("E/S, RAID e SSD (Etapa 2)", [
        ("io_trace [off|resumo|detalhado]", "mostra a fila de E/S gerada por cada comando"),
        ("io_sched [fcfs|sstf|scan|cscan|look|clook]", "consulta/troca (🔒) o algoritmo do braço"),
        ("io_simulate [--alg A | --all] [--head H] [--tracks N] [--dir up|down] t1 t2 ...",
         "escalona uma fila de trilhas informada"),
        ("disk_status | ssd_status [N]", "discos, cabeças, RAID / FTL e desgaste do SSD"),
        ("raid_map <arq> | raid_test <arq> [--disk N] 🔒", "distribuição no RAID / teste de falha"),
        ("raid_fail <N> 🔒 | raid_replace <N> 🔒 | raid_check 🔒", "falha, reconstrução e verificação de paridade"),
    ]),
    ("Máquina", [
        ("format [--alloc E] [--block-size B] [--blocks N] [--raid R] [--disks N] [--disk-type hdd|ssd] "
         "[--bpt N] [--wl on|off] [--sched A] [--reserved 4MB] [--virtual 128KB] [--page-size 4KB] "
         "[--kernel-size 1MB] [--root-password P] [-y] 🔒",
         "monta hardware novo, formata e instala o sistema base"),
    ]),
    ("Outros", [
        ("repeat <N> <comando> | source <roteiro.txt>", "repete um comando / executa roteiro do computador"),
        ("clear | help | exit", "limpa a tela / esta ajuda / sai (a máquina já está salva)"),
    ]),
]


class Shell(SecurityCommands, MemoryCommands, ProcessCommands, cmd.Cmd):
    def __init__(self, kernel: Kernel, image_path: str, console: Console, interactive: bool = True):
        super().__init__()
        self.kernel = kernel
        self.image_path = image_path
        self.console = console
        self.interactive = interactive
        self.cwd = ROOT_ID
        self.trace = "resumo"
        self.sec_trace = False
        self.last_error: str | None = None
        self.session: Credentials | None = self.root_credentials()
        self._update_prompt()

    # ================================================================ sessão
    def root_credentials(self) -> Credentials | None:
        acc = self.kernel.accounts
        if acc is not None and "root" in acc.users:
            return acc.credentials("root")
        if self.kernel.fs is not None:
            return Credentials(0, 0, "root", "root", frozenset({0}))
        return None

    @property
    def cred(self) -> Credentials:
        if self.session is None:
            raise FSError("nenhum usuário autenticado: use 'login --user <nome>'")
        return self.session

    @property
    def fs(self):
        if self.kernel.fs is None:
            raise FSError(self.kernel.fs_error or "sistema de arquivos não montado")
        return self.kernel.fs

    @property
    def mon(self):
        self.fs
        return self.kernel.monitor

    @property
    def cwd_path(self) -> str:
        fs = self.kernel.fs
        if fs is None or self.cwd not in fs.inodes:
            return "/"
        return fs.path_of(fs.inodes[self.cwd])

    def prompt_text(self) -> str:
        if self.session is None:
            return "simos (sem sessão)> "
        return f"{self.session.name}@simos:{self.cwd_path}{'#' if self.session.is_root else '$'} "

    def _update_prompt(self) -> None:
        text = self.prompt_text()
        if self.interactive and sys.stdout.isatty() and self.session is not None:
            user, _, rest = text.partition("@simos:")
            color = "31" if self.session.is_root else "32"
            # \001 e \002 avisam o readline que as sequências ANSI não ocupam espaço na tela.
            self.prompt = (f"\001\033[1;{color}m\002{user}@simos\001\033[0m\002:"
                           f"\001\033[1;34m\002{rest[:-2]}\001\033[0m\002{rest[-2:]}")
        else:
            self.prompt = text

    def _ok(self, msg: str) -> None:
        self.console.print(Text(msg, style="dim"))

    def ask_secret(self, prompt: str, given: str | None) -> str:
        """Senha vinda da opção (--password) ou digitada com eco de '*'."""
        if given is not None:
            self.console.print(Text(f"{prompt}{'*' * len(given)}"))
            return given
        if not self.interactive:
            raise UsageError("em roteiros a senha deve ser informada com --password")
        return read_secret(prompt)

    def ask_line(self, prompt: str) -> str:
        """Pergunta interativa (confirmação, nome de usuário). A versão web redefine este método."""
        return input(prompt)

    # ================================================================ ciclo de comando
    def onecmd(self, line: str) -> bool:
        self.last_error = None
        name, _, _ = self.parseline(line)
        if self.kernel.monitor is not None:
            self.kernel.monitor.decisions = []
        try:
            recovery = self.kernel.fs is None and name == "format"  # console de recuperação
            if name and name not in NO_LOGIN and not recovery:
                self.cred
                if name in PRIVILEGED and self.kernel.monitor is not None:
                    self.kernel.monitor.require_root(self.cred, name)
                elif name in PRIVILEGED and not self.cred.is_root:
                    raise PrivilegeError(name, self.cred)
            return bool(super().onecmd(line))
        except AccessDenied as e:
            self.last_error = str(e)
            self.console.print(sec_render.render_acl_check(e.decision, str(e)[0].upper() + str(e)[1:] + "."))
        except PrivilegeError as e:
            self.last_error = str(e)
            self.console.print(sec_render.render_privilege_denied(str(e)))
        except FSError as e:
            self.last_error = str(e)
            self.console.print(Text(f"erro: {e}", style="bold red"))
        except UsageError as e:
            self.last_error = str(e)
            self.console.print(Text(f"uso incorreto: {e} (veja 'help')", style="bold yellow"))
        return False

    def postcmd(self, stop, line):
        """Após cada comando: alertas → log, rastro de ACL, fila de E/S despachada, máquina salva."""
        alerts = self.kernel.flush_alerts()
        for a in alerts:
            self.console.print(Text(f"[ALERTA DE INTEGRIDADE] {a}", style="bold red"))
        mon = self.kernel.monitor
        if self.sec_trace and mon is not None and mon.decisions:
            self.console.print(sec_render.render_acl_trace(mon.decisions))
            mon.decisions = []
        report = self.kernel.io.dispatch()
        if report is not None and self.trace != "off":
            self.console.print()
            self.console.print(io_render.render_io_report(report, self.kernel, self.trace == "detalhado"))
        mm = self.kernel.memory
        if mm is not None and mm.report_due():
            self.console.print(mem_render.render_mem_report(mm))
        self.kernel.save(self.image_path)
        fs = self.kernel.fs
        if fs is None or self.cwd not in fs.inodes:
            self.cwd = ROOT_ID
        self._update_prompt()
        return stop

    def emptyline(self):
        return False

    def default(self, line):
        self.console.print(Text(f"comando desconhecido: '{line.split()[0]}' (digite 'help')", style="bold yellow"))

    def completedefault(self, text, line, begidx, endidx):
        """Autocompleta caminhos do sistema de arquivos simulado."""
        fs = self.kernel.fs
        if fs is None:
            return []
        head, sep, prefix = text.rpartition("/")
        try:
            d = fs.resolve(head or "/", self.cwd) if sep else fs.inodes[self.cwd]
        except (FSError, KeyError):
            return []
        if not d.is_dir:
            return []
        base = text[: len(text) - len(prefix)]
        return [
            base + child.name + ("/" if child.is_dir else "")
            for child in fs.sorted_children(d)
            if child.name.startswith(prefix)
        ]

    def run_lines(self, lines: list[str], echo_prefix: str | None = None) -> bool:
        """Executa comandos ecoando cada um. Linhas com '#' são exibidas como comentário."""
        for line in lines:
            stripped = line.strip()
            if not stripped:
                self.console.print()
                continue
            if stripped.startswith("#"):
                self.console.print(Text(stripped, style="italic grey62"))
                continue
            prefix = echo_prefix if echo_prefix is not None else self.prompt_text()
            self.console.print(Text(prefix, style="bold cyan") + Text(stripped, style="bold"))
            stop = self.onecmd(stripped)
            self.postcmd(stop, stripped)
            if stop:
                return True
        return False

    def run_script(self, path: str) -> bool:
        try:
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError as e:
            raise FSError(f"não foi possível ler o roteiro '{path}': {e.strerror}") from None
        return self.run_lines(lines)

    # ================================================================ navegação
    def do_pwd(self, arg):
        self.console.print(self.cwd_path)

    def do_cd(self, arg):
        _, _, pos = parse_args(arg)
        self.cwd = self.mon.chdir(self.cred, pos[0] if pos else "/", self.cwd).id

    def do_ls(self, arg):
        flags, _, pos = parse_args(arg, flags={"-l"})
        nodes = self.mon.listdir(self.cred, pos[0] if pos else ".", self.cwd)
        self.console.print(render.render_ls(self.fs, nodes, "-l" in flags, self.kernel.accounts))

    def do_tree(self, arg):
        _, _, pos = parse_args(arg)
        start = self.mon.walk(self.cred, pos[0] if pos else "/", self.cwd)
        if not start.is_dir:
            raise FSError(f"'{pos[0]}' não é um diretório")
        self.mon.check(self.cred, start, R | X)
        cred = self.cred
        visible = lambda d: self.mon.can(cred, d, R | X)  # noqa: E731
        self.console.print(render.render_tree(self.fs, start, visible))

    # ================================================================ criar
    def do_mkdir(self, arg):
        flags, _, pos = parse_args(arg, flags={"-p", "--parents"}, aliases={"--parents": "-p"})
        if not pos:
            raise UsageError("mkdir [-p] <diretório>...")
        for path in pos:
            d = self.mon.mkdir(self.cred, path, self.cwd, parents="-p" in flags)
            self._ok(f"diretório criado: {self.fs.path_of(d)}")

    def _payload(self, name: str, opts: dict, text_parts: list[str], allow_empty: bool,
                 escapes: bool = False) -> bytes:
        if "--size" in opts and ("--content" in opts or text_parts):
            raise UsageError("use --size ou um texto, não ambos")
        if "--size" in opts:
            return generate_content(name, parse_size(opts["--size"]))
        text = opts["--content"] if "--content" in opts else " ".join(text_parts) if text_parts else None
        if text is not None:
            if escapes:  # -e: interpreta \n e \t (para escrever roteiros de várias linhas)
                text = text.replace("\\n", "\n").replace("\\t", "\t")
            return text.encode()
        if not allow_empty:
            raise UsageError("informe um texto ou --size N")
        return b""

    def _report_blocks(self, verb: str, inode) -> None:
        meta, data = self.fs.blocks_of(inode)
        where = compress_runs(data) if data else "nenhum bloco de dados"
        if meta:
            where = f"índice {meta[0]} → {where}"
        cipher = " | conteúdo cifrado" if inode.encrypted else ""
        self._ok(f"{verb}: {self.fs.path_of(inode)} ({fmt_size(inode.size)}; blocos lógicos: {where}{cipher})")

    def do_create(self, arg):
        flags, opts, pos = parse_args(arg, flags={"-e"}, options={"--size", "--content", "--key"},
                                      aliases={"-s": "--size", "-c": "--content", "-k": "--key"})
        if len(pos) != 1:
            raise UsageError('create <arquivo> [--size 10KB | --content "texto"] [-e] [--key K]')
        name = pos[0].rstrip("/").rpartition("/")[2]
        payload = self._payload(name, opts, [], allow_empty=True, escapes="-e" in flags)
        f = self.mon.create(self.cred, pos[0], self.cwd, payload, key=opts.get("--key"))
        self._report_blocks("arquivo criado", f)

    def do_touch(self, arg):
        self.do_create(arg)

    # ================================================================ ler
    def do_cat(self, arg):
        flags, opts, pos = parse_args(arg, flags={"-a", "--all"}, options={"--key"},
                                      aliases={"--all": "-a", "-k": "--key"})
        if len(pos) != 1:
            raise UsageError("cat [-a] <arquivo> [--key K]")
        try:
            data = self.mon.read(self.cred, pos[0], self.cwd, key=opts.get("--key"))
        except EncryptedContent as e:
            cipher = e.blob[HEADER_SIZE:HEADER_SIZE + 24]
            self.console.print(Text(f"[CONTEÚDO CRIPTOGRAFADO] 0x{cipher.hex().upper()}… "
                                    f"({len(e.blob) - HEADER_SIZE} bytes cifrados)", style="bold yellow"))
            self.console.print(Text("use --key <chave> para decifrar", style="dim"))
            return
        shown = data if "-a" in flags else data[:CAT_LIMIT]
        self.console.print(Text(shown.decode(errors="replace")), end="" if shown.endswith(b"\n") else "\n")
        if len(shown) < len(data):
            self.console.print(Text(f"... ({len(data) - len(shown)} bytes omitidos; use cat -a)", style="dim"))

    def do_read_file(self, arg):
        self.do_cat(arg)

    def do_stat(self, arg):
        _, _, pos = parse_args(arg)
        if len(pos) != 1:
            raise UsageError("stat <caminho>")
        node = self.mon.stat(self.cred, pos[0], self.cwd)
        self.console.print(render.render_stat(self.fs, node, self.kernel.accounts))

    # ================================================================ atualizar
    def _update(self, arg, verb, append=False, create_missing=False):
        flags, opts, pos = parse_args(arg, flags={"-e"}, options={"--size", "--key"},
                                      aliases={"-s": "--size", "-k": "--key"})
        if not pos:
            raise UsageError(f"{verb} <arquivo> <texto> | --size N [-e] [--key K]")
        name = pos[0].rstrip("/").rpartition("/")[2]
        payload = self._payload(name, opts, pos[1:], allow_empty=False, escapes="-e" in flags)
        key = opts.get("--key")
        if create_missing and not self.fs.exists(pos[0], self.cwd):
            f = self.mon.create(self.cred, pos[0], self.cwd, payload, key=key)
            self._report_blocks("arquivo criado", f)
            return
        f = self.mon.write(self.cred, pos[0], self.cwd, payload, key=key, append=append)
        self._report_blocks("arquivo atualizado", f)

    def do_write(self, arg):
        self._update(arg, "write")

    def do_write_file(self, arg):
        self._update(arg, "write_file", create_missing=True)

    def do_append(self, arg):
        self._update(arg, "append", append=True)

    def do_mv(self, arg):
        _, _, pos = parse_args(arg)
        if len(pos) != 2:
            raise UsageError("mv <origem> <destino>")
        node = self.mon.move(self.cred, pos[0], pos[1], self.cwd)
        self._ok(f"movido: {pos[0]} → {self.fs.path_of(node)}")

    # ================================================================ deletar
    def do_rm(self, arg):
        flags, _, pos = parse_args(arg, flags={"-r", "-rf", "--recursive"}, aliases={"--recursive": "-r", "-rf": "-r"})
        if not pos:
            raise UsageError("rm [-r] <caminho>...")
        for path in pos:
            n = self.mon.remove(self.cred, path, self.cwd, recursive="-r" in flags)
            self._ok(f"removido: {path}" + (f" ({n} objetos)" if n > 1 else ""))

    def do_rmdir(self, arg):
        _, _, pos = parse_args(arg)
        if not pos:
            raise UsageError("rmdir <diretório>...")
        for path in pos:
            self.mon.rmdir(self.cred, path, self.cwd)
            self._ok(f"diretório removido: {path}")

    # ================================================================ sistema de arquivos
    def do_fs_status(self, arg):
        flags, _, pos = parse_args(arg, flags={"--details"}, aliases={"-d": "--details"})
        if pos:
            raise UsageError("fs_status [--details]")
        report = analyze(self.fs)
        c = self.console
        c.print(render.render_header(report))
        c.print()
        if "--details" in flags:
            c.print(render.render_block_list(self.fs, report))
            c.print()
        c.print(render.render_grid(self.fs, report))
        c.print()
        c.print(render.render_fragmentation(report))

    def do_status(self, arg):
        self.do_fs_status(arg)

    def do_defrag(self, arg):
        result = self.fs.compact()
        self.console.print(Text("Compactação concluída.", style="bold green"))
        self.console.print(
            f"  blocos movidos: {result['moved']} | trechos livres: {result['segments_before']} → "
            f"{result['segments_after']} | maior trecho livre: {result['largest_before']} → "
            f"{result['largest_after']} blocos"
        )
        self.console.print()
        self.console.print(render.render_grid(self.fs, analyze(self.fs)))

    def do_compact(self, arg):
        self.do_defrag(arg)

    # ================================================================ E/S (Etapa 2)
    def do_io_trace(self, arg):
        _, _, pos = parse_args(arg)
        if pos:
            if pos[0] not in TRACE_MODES:
                raise UsageError(f"io_trace [{'|'.join(TRACE_MODES)}]")
            self.trace = pos[0]
        self._ok(f"exibição da fila de E/S: {self.trace}")

    def do_io_sched(self, arg):
        _, _, pos = parse_args(arg)
        if pos:
            self.mon.require_root(self.cred, "io_sched")
            try:
                self.kernel.io.set_algorithm(pos[0])
            except ValueError as e:
                raise UsageError(str(e)) from None
        self._ok(f"escalonador do braço do disco: {self.kernel.io_label}")

    def do_io_simulate(self, arg):
        flags, opts, pos = parse_args(
            arg, flags={"--all"}, options={"--alg", "--head", "--tracks", "--dir"},
            aliases={"-a": "--alg", "-h": "--head", "-t": "--tracks"},
        )
        if not pos:
            raise UsageError("io_simulate [--alg A | --all] [--head H] [--tracks N] [--dir up|down] t1 t2 ...")
        tracks = [parse_int(t, "trilha") for t in pos]
        head = parse_int(opts.get("--head", "0"), "--head")
        n_tracks = parse_int(opts.get("--tracks", "200"), "--tracks")
        if not 0 <= head < n_tracks or any(not 0 <= t < n_tracks for t in tracks):
            raise UsageError(f"cabeça e trilhas devem estar entre 0 e {n_tracks - 1}")
        direction = {"up": UP, "down": DOWN, "subindo": UP, "descendo": DOWN}.get(opts.get("--dir", "up"))
        if direction is None:
            raise UsageError("--dir deve ser up ou down")
        try:
            algs = list(ALGORITHMS) if "--all" in flags else [normalize(opts.get("--alg", self.kernel.io.algorithm))]
        except ValueError as e:
            raise UsageError(str(e)) from None
        results = [schedule(a, head, tracks, n_tracks, direction) for a in algs]
        for r in results:
            self.console.print(io_render.render_schedule(r, tracks, prefix="[E/S] "))
            self.console.print()
        if len(results) > 1:
            self.console.print(io_render.render_compare(results))

    def do_disk_status(self, arg):
        self.console.print(io_render.render_disk_status(self.kernel))

    def do_io_status(self, arg):
        self.do_disk_status(arg)

    # ================================================================ RAID
    def _raid(self):
        raid = self.kernel.raid
        if raid is None:
            raise FSError("a máquina não usa RAID (formate com --raid 0, 1, 4 ou 5)")
        return raid

    def _disk_arg(self, text: str) -> int:
        n = parse_int(text, "o número do disco")
        if not 1 <= n <= len(self.kernel.disks):
            raise UsageError(f"disco inválido: use de 1 a {len(self.kernel.disks)}")
        return n - 1

    def do_raid_map(self, arg):
        self._raid()
        _, _, pos = parse_args(arg)
        if len(pos) != 1:
            raise UsageError("raid_map <arquivo>")
        node = self.mon.stat(self.cred, pos[0], self.cwd)
        self.console.print(io_render.render_raid_map(self.kernel, node))

    def do_raid_fail(self, arg):
        raid = self._raid()
        _, _, pos = parse_args(arg)
        if len(pos) != 1:
            raise UsageError("raid_fail <N>")
        disk = self._disk_arg(pos[0])
        raid.fail_disk(disk)
        style = "bold yellow" if raid.status() == "DEGRADADO" else "bold red"
        self.console.print(Text(f"* Falha forçada no {raid.disks[disk].name}! Conteúdo do disco perdido. "
                                f"Arranjo RAID {raid.level}: {raid.status()}", style=style))

    def do_raid_replace(self, arg):
        raid = self._raid()
        _, _, pos = parse_args(arg)
        if len(pos) != 1:
            raise UsageError("raid_replace <N>")
        disk = self._disk_arg(pos[0])
        n = self.kernel.replace_disk(disk)
        self.console.print(Text(f"{raid.disks[disk].name} substituído por um disco novo e reconstruído "
                                f"({n} blocos). Arranjo RAID {raid.level}: {raid.status()}", style="bold green"))

    def do_raid_check(self, arg):
        raid = self._raid()
        bad = raid.scrub()
        if bad:
            self.console.print(Text(f"paridade INCONSISTENTE nas faixas: {bad}", style="bold red"))
        else:
            self.console.print(Text(f"paridade consistente nas {raid.num_stripes} faixas "
                                    "(XOR de cada faixa = 0)", style="bold green"))

    def do_raid_test(self, arg):
        raid = self._raid()
        _, opts, pos = parse_args(arg, options={"--disk"}, aliases={"-d": "--disk"})
        if len(pos) != 1:
            raise UsageError("raid_test <arquivo> [--disk N]")
        fs = self.fs
        inode = fs.resolve(pos[0], self.cwd)
        if inode.is_dir:
            raise FSError(f"'{pos[0]}' é um diretório")
        _, data = fs.blocks_of(inode)
        if "--disk" in opts:
            disk = self._disk_arg(opts["--disk"])
        elif data:
            disk = raid.locate(data[-1])[0]
        else:
            raise FSError("arquivo vazio: não há blocos para testar")
        original = hashlib.sha256(fs.read(pos[0], self.cwd)).hexdigest()
        self.kernel.io.dispatch()  # a leitura de referência não entra no relatório
        c = self.console
        c.print(Text("[TESTE DE FALHA SIMULADO]", style="bold"))
        raid.fail_disk(disk)
        c.print(Text(f"* Falha forçada no {raid.disks[disk].name}! Arranjo RAID {raid.level}: {raid.status()}",
                     style="bold yellow"))
        try:
            recovered = fs.read(pos[0], self.cwd)
        except FSError as e:
            self.kernel.io.dispatch()
            c.print(Text(f"* {e}", style="bold red"))
            c.print(Text("Reconstrução [FALHOU]", style="bold red"))
            return
        report = self.kernel.io.dispatch()
        events = [e.text for e in report.events] if report else []
        for ev in events:
            c.print(Text(f"* Recuperando {ev}", style="green"))
        if not events:
            name = raid.disks[disk].name
            if raid.level == "1":
                why = f"leituras atendidas pelo espelho sobrevivente; a cópia do {name} não fez falta"
            elif all(raid.parity_disk(raid.locate(b)[1]) == disk for b in data):
                why = f"o {name} guardava só a paridade das faixas do arquivo; os dados são lidos diretamente"
            else:
                why = f"nenhum bloco de dados do arquivo estava no {name}"
            c.print(Text(f"* Sem reconstrução necessária: {why}", style="green"))
        ok = hashlib.sha256(recovered).hexdigest() == original
        c.print(Text(f"* SHA-256 do conteúdo lido {'=' if ok else '≠'} SHA-256 original "
                     f"({original[:16]}…) -> Reconstrução {'[OK]' if ok else '[FALHOU]'}",
                     style="bold green" if ok else "bold red"))
        c.print(Text(f"(o arranjo continua {raid.status()}: use 'raid_replace {disk + 1}' para reconstruir o disco)",
                     style="dim"))

    # ================================================================ SSD
    def do_ssd_status(self, arg):
        _, _, pos = parse_args(arg)
        ssds = [d for d in self.kernel.disks if isinstance(d, SSD)]
        if not ssds:
            raise FSError("a máquina não tem SSD (formate com --disk-type ssd)")
        if pos:
            disk = self.kernel.disks[self._disk_arg(pos[0])]
            if not isinstance(disk, SSD):
                raise FSError(f"{disk.name} não é um SSD")
            ssds = [disk]
        for d in ssds:
            self.console.print(io_render.render_ssd_status(d))

    # ================================================================ máquina
    def do_format(self, arg):
        flags, opts, pos = parse_args(
            arg,
            flags={"-y", "--yes"},
            options={"--alloc", "--block-size", "--blocks", "--raid", "--disks", "--disk-type",
                     "--bpt", "--wl", "--sched", "--root-password", "--reserved", "--virtual", "--page-size",
                     "--kernel-size"},
            aliases={"--yes": "-y", "-a": "--alloc", "-b": "--block-size", "-n": "--blocks"},
        )
        if pos:
            raise UsageError("format [--alloc E] [--block-size B] [--blocks N] [--raid R] [--disks N] "
                             "[--disk-type hdd|ssd] [--bpt N] [--wl on|off] [--sched A] [--reserved R] "
                             "[--virtual V] [--page-size P] [--kernel-size K] [--root-password P] [-y]")
        old = self.kernel.config
        cfg = HardwareConfig(**vars(old))
        if "--block-size" in opts:
            cfg.block_size = parse_size(opts["--block-size"])
        if "--blocks" in opts:
            cfg.blocks = parse_int(opts["--blocks"], "--blocks")
        if "--disk-type" in opts:
            cfg.disk_type = opts["--disk-type"].lower()
        if "--bpt" in opts:
            cfg.blocks_per_track = parse_int(opts["--bpt"], "--bpt")
        if "--wl" in opts:
            if opts["--wl"] not in ("on", "off"):
                raise UsageError("--wl deve ser on ou off")
            cfg.wear_leveling = opts["--wl"] == "on"
        if "--raid" in opts:
            level = opts["--raid"].lower()
            cfg.raid = None if level in ("none", "nenhum") else level
            if "--disks" not in opts:
                cfg.disks = 1 if cfg.raid is None else max(cfg.disks, {"0": 2, "1": 2, "4": 3, "5": 3}.get(cfg.raid, 2))
        if "--disks" in opts:
            cfg.disks = parse_int(opts["--disks"], "--disks")
        for opt, attr in (("--reserved", "ram_reserved"), ("--virtual", "ram_virtual"),
                          ("--page-size", "page_size"), ("--kernel-size", "ram_kernel")):
            if opt in opts:
                setattr(cfg, attr, parse_size(opts[opt]))
        strategy = opts.get("--alloc", self.kernel.fs.allocator.key if self.kernel.fs else "indexed")
        try:
            sched = normalize(opts.get("--sched", self.kernel.io.algorithm))
        except ValueError as e:
            raise UsageError(str(e)) from None
        root_password = opts.get("--root-password", "root")
        new_kernel = Kernel.create(cfg, strategy, sched, root_password=root_password)
        fs = self.kernel.fs
        if self.interactive and "-y" not in flags and (fs is None or len(fs.inodes) > 1):
            answer = self.ask_line("Isso apagará todo o conteúdo dos discos. Confirmar? (s/N) ")
            if answer.strip().lower() not in ("s", "sim", "y", "yes"):
                self._ok("formatação cancelada")
                return
        install_io = new_kernel.io.dispatch()
        self.kernel, self.cwd = new_kernel, ROOT_ID
        self.session = self.root_credentials()
        vol = new_kernel.volume
        self.console.print(Text(
            f"Máquina montada: {vol.describe()} | {cfg.blocks} blocos de {fmt_size(cfg.block_size)} por disco | "
            f"volume de {vol.num_blocks} blocos ({fmt_size(vol.num_blocks * vol.block_size)})", style="bold green"))
        meta = new_kernel.fs.layout.data_start
        self.console.print(Text(
            f"Sistema de arquivos criado: alocação {new_kernel.fs.allocator.label} | "
            f"{plural(meta, 'bloco')} de metadados | {new_kernel.fs.layout.inode_count} i-nodes"
            + (f" | escalonador {new_kernel.io_label}" if cfg.disk_type == "hdd" else ""), style="bold green"))
        self.console.print(Text(
            f"Sistema base instalado (/etc, /home, /root, /var/log; {install_io.total_requests} requisições de E/S). "
            f"Sessão: root (MODO_KERNEL)"
            + (" | senha padrão do root: 'root' — troque com passwd" if "--root-password" not in opts else ""),
            style="dim"))
        for line in mem_render.render_boot(new_kernel):
            self.console.print(line)

    # ================================================================ outros
    def do_repeat(self, arg):
        count, _, command = arg.strip().partition(" ")
        if not command.strip():
            raise UsageError("repeat <N> <comando>")
        n = parse_int(count, "N")
        saved, self.console = self.console, Console(file=io.StringIO())
        requests = tracks = done = 0
        try:
            for _ in range(n):
                self.onecmd(command)
                self.kernel.flush_alerts()
                report = self.kernel.io.dispatch()
                if report:
                    requests += report.total_requests
                    tracks += sum(b.schedule.total for b in report.batches if b.schedule)
                if self.last_error:
                    break
                done += 1
        finally:
            self.console = saved
        if self.last_error:
            self.console.print(Text(f"erro na repetição {done + 1}: {self.last_error}", style="bold red"))
        self.console.print(Text(f"'{command.strip()}' executado {plural(done, 'vez', 'vezes')} | E/S: "
                                f"{plural(requests, 'requisição', 'requisições')}"
                                + (f", {tracks} trilhas percorridas" if tracks else ""), style="dim"))

    def do_source(self, arg):
        _, _, pos = parse_args(arg)
        if len(pos) != 1:
            raise UsageError("source <roteiro.txt>")
        return self.run_script(pos[0])

    def do_clear(self, arg):
        self.console.clear()

    def do_help(self, arg):
        table = Table(box=box.SIMPLE_HEAD, show_header=False, pad_edge=False)
        table.add_column(style="bold cyan")
        table.add_column()
        for section, commands in HELP:
            table.add_row(Text(section, style="bold underline"), "")
            for usage, desc in commands:
                table.add_row(Text("  " + usage), Text(desc))  # Text: '[a|b]' não é marcação do rich
        self.console.print(table)
        self.console.print(Text("🔒 = operação privilegiada (MODO_KERNEL: root ou sudo). Caminhos podem ser "
                                "absolutos (/home/user/doc.txt) ou relativos (doc.txt, ../x).", style="dim"))

    def do_exit(self, arg):
        return True

    def do_quit(self, arg):
        return True

    def do_EOF(self, arg):
        self.console.print()
        return True
