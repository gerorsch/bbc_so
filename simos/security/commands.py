"""Comandos de segurança do shell (Etapa 3). Misturado à classe Shell."""

import re
import shlex

from rich import box
from rich.table import Table
from rich.text import Text

from ..cli import UsageError, parse_args, parse_int
from ..fs.diagnostics import analyze
from ..fs.errors import FSError
from ..fs.integrity import sha256
from . import render as sec_render
from .acl import mode_string
from .audit import LOG_PATH
from .crypto import HEADER_SIZE

MAX_EXEC_DEPTH = 4
NOT_UNDER_SUDO = {"login", "logout", "sudo", "exit", "quit", "EOF"}


class SecurityCommands:
    _exec_depth = 0

    # ================================================================ sessão
    def do_login(self, arg):
        _, opts, pos = parse_args(arg, options={"--user", "--password"}, aliases={"-u": "--user", "-p": "--password"})
        name = opts.get("--user") or (pos[0] if pos else None)
        if not name:
            if not self.interactive:
                raise UsageError("login --user <nome> [--password <senha>]")
            name = self.ask_line("Usuário: ").strip()
        password = self.ask_secret("Senha: ", opts.get("--password"))
        acc = self.kernel.accounts
        if not acc.authenticate(name, password):
            self.kernel.audit.record("AUTH", f"FALHA de login para '{name}'")
            self.console.print(Text("Falha na autenticação: usuário ou senha incorretos. "
                                    "Tentativa registrada nos logs do sistema.", style="bold red"))
            return
        self.session = acc.credentials(name)
        self.kernel.audit.record("AUTH", f"login de '{name}' (uid {self.session.uid}) em {self.session.mode}")
        home = acc.user(name).home
        try:
            self.cwd = self.mon.chdir(self.session, home, self.cwd).id
        except FSError:
            self.cwd = 0
        t = Text(f"Autenticado com sucesso. Usuário: '{name}' | Grupo: '{self.session.group_name}' | Modo: ")
        t.append(self.session.mode, style="bold red" if self.session.is_root else "bold green")
        self.console.print(t)

    def do_logout(self, arg):
        name = self.cred.name
        self.kernel.audit.record("AUTH", f"logout de '{name}'")
        self.session = None
        self.cwd = 0
        self._ok(f"sessão de '{name}' encerrada. Use 'login --user <nome>'.")

    def do_whoami(self, arg):
        t = Text(self.cred.name + "  ")
        t.append(self.cred.mode, style="bold red" if self.cred.is_root else "bold green")
        self.console.print(t)

    def _groups_of(self, name: str) -> list[str]:
        acc = self.kernel.accounts
        return [acc.group_name(g) for g in sorted(acc.gids_of(name))]

    def do_id(self, arg):
        _, _, pos = parse_args(arg)
        cred = self.kernel.accounts.credentials(pos[0]) if pos else self.cred
        self.console.print(sec_render.render_identity(cred, self._groups_of(cred.name)))

    def do_groups(self, arg):
        _, _, pos = parse_args(arg)
        name = pos[0] if pos else self.cred.name
        self.console.print(f"{name}: {' '.join(self._groups_of(name))}")

    def do_users(self, arg):
        acc = self.kernel.accounts
        table = Table(title="[USUÁRIOS] (/etc/passwd + /etc/group)", title_style="bold", title_justify="left",
                      box=box.SIMPLE_HEAD)
        for col in ("usuário", "uid", "grupo primário", "grupos", "home", "sudo"):
            table.add_column(col)
        for u in sorted(acc.users.values(), key=lambda u: u.uid):
            table.add_row(u.name, str(u.uid), acc.group_name(u.gid), ", ".join(self._groups_of(u.name)),
                          u.home, "sim" if acc.is_admin(u.name) else "—")
        self.console.print(table)

    # ================================================================ contas (root)
    def _new_password(self, given: str | None) -> str:
        if given is not None:
            return self.ask_secret("Nova senha: ", given)
        first = self.ask_secret("Nova senha: ", None)
        if self.ask_secret("Repita a senha: ", None) != first:
            raise FSError("as senhas não conferem")
        return first

    def do_useradd(self, arg):
        _, opts, pos = parse_args(arg, options={"--password", "--group", "--groups", "--gecos"},
                                  aliases={"-p": "--password", "-g": "--group", "-G": "--groups"})
        if len(pos) != 1:
            raise UsageError("useradd <nome> [--password P] [--group G] [--groups g1,g2] [--gecos texto]")
        name = pos[0]
        acc = self.kernel.accounts
        extra = [g for g in opts.get("--groups", "").split(",") if g]
        password = self._new_password(opts.get("--password"))
        fs = self.fs
        with fs.transaction():
            user = acc.add_user(name, password, opts.get("--group"), extra, opts.get("--gecos", ""))
            acc.save()
            if not fs.exists(user.home):
                fs.mkdir(user.home, uid=user.uid, gid=user.gid, mode=0o750)
        self.kernel.audit.record("CONTA", f"usuário '{name}' criado (uid {user.uid}, grupo "
                                          f"{acc.group_name(user.gid)}) por {self.cred.label}")
        self._ok(f"usuário '{name}' criado: uid {user.uid}, grupo '{acc.group_name(user.gid)}', "
                 f"grupos {self._groups_of(name)}, home {user.home} (750)")

    def do_userdel(self, arg):
        flags, _, pos = parse_args(arg, flags={"--remove-home", "-r"}, aliases={"-r": "--remove-home"})
        if len(pos) != 1:
            raise UsageError("userdel <nome> [--remove-home]")
        acc = self.kernel.accounts
        fs = self.fs
        with fs.transaction():
            user = acc.del_user(pos[0])
            acc.save()
            if "--remove-home" in flags and fs.exists(user.home):
                fs.remove(user.home, recursive=True)
        self.kernel.audit.record("CONTA", f"usuário '{pos[0]}' removido por {self.cred.label}")
        self._ok(f"usuário '{pos[0]}' removido" + (" (home apagada)" if "--remove-home" in flags else ""))

    def do_groupadd(self, arg):
        _, opts, pos = parse_args(arg, options={"--gid"})
        if len(pos) != 1:
            raise UsageError("groupadd <nome> [--gid N]")
        acc = self.kernel.accounts
        g = acc.add_group(pos[0], parse_int(opts["--gid"], "--gid") if "--gid" in opts else None)
        acc.save()
        self.kernel.audit.record("CONTA", f"grupo '{g.name}' (gid {g.gid}) criado por {self.cred.label}")
        self._ok(f"grupo '{g.name}' criado (gid {g.gid})")

    def do_groupdel(self, arg):
        _, _, pos = parse_args(arg)
        if len(pos) != 1:
            raise UsageError("groupdel <nome>")
        acc = self.kernel.accounts
        acc.del_group(pos[0])
        acc.save()
        self.kernel.audit.record("CONTA", f"grupo '{pos[0]}' removido por {self.cred.label}")
        self._ok(f"grupo '{pos[0]}' removido")

    def do_usermod(self, arg):
        _, opts, pos = parse_args(arg, options={"--add-group", "--remove-group"},
                                  aliases={"-a": "--add-group", "-r": "--remove-group"})
        if len(pos) != 1 or not opts:
            raise UsageError("usermod <nome> --add-group G | --remove-group G")
        acc = self.kernel.accounts
        if "--add-group" in opts:
            acc.add_member(pos[0], opts["--add-group"])
        if "--remove-group" in opts:
            acc.remove_member(pos[0], opts["--remove-group"])
        acc.save()
        self.kernel.audit.record("CONTA", f"grupos de '{pos[0]}' alterados por {self.cred.label}: "
                                          f"{self._groups_of(pos[0])}")
        self._ok(f"{pos[0]}: grupos {self._groups_of(pos[0])} (vale a partir do próximo login)")

    def do_passwd(self, arg):
        _, opts, pos = parse_args(arg, options={"--password", "--old"}, aliases={"-p": "--password"})
        target = pos[0] if pos else self.cred.name
        acc = self.kernel.accounts
        acc.user(target)
        if target != self.cred.name:
            self.mon.require_root(self.cred, "passwd (de outro usuário)")
        elif not self.cred.is_root:
            old = self.ask_secret("Senha atual: ", opts.get("--old"))
            if not acc.authenticate(target, old):
                self.kernel.audit.record("AUTH", f"FALHA ao trocar senha de '{target}': senha atual incorreta")
                raise FSError("senha atual incorreta")
        acc.set_password(target, self._new_password(opts.get("--password")))
        acc.save()
        self.kernel.audit.record("CONTA", f"senha de '{target}' alterada por {self.cred.label}")
        self._ok(f"senha de '{target}' atualizada (hash PBKDF2-SHA256 com salt novo em /etc/shadow)")

    # ================================================================ sudo
    def do_sudo(self, arg):
        text = arg.strip()
        password = None
        m = re.match(r"^(?:--password|-p)(?:=|\s+)(\"[^\"]*\"|'[^']*'|\S+)\s+(.*)$", text)
        if m:
            password, text = shlex.split(m.group(1))[0], m.group(2)
        if not text:
            raise UsageError("sudo [--password P] <comando>")
        command = text.split()[0]
        if command in NOT_UNDER_SUDO:
            raise UsageError(f"'{command}' não pode ser executado com sudo")
        cred = self.cred
        if cred.is_root:
            return self.onecmd(text)
        acc = self.kernel.accounts
        if not acc.is_admin(cred.name):
            self.kernel.audit.record("SUDO", f"NEGADO: '{cred.name}' não pertence ao grupo admin (comando: {text})")
            self.console.print(sec_render.render_privilege_denied(
                f"'{cred.name}' não está no grupo admin (sudoers): não pode usar sudo."))
            return
        if not acc.authenticate(cred.name, self.ask_secret(f"[sudo] senha de {cred.name}: ", password)):
            self.kernel.audit.record("SUDO", f"FALHA de autenticação de '{cred.name}' (comando: {text})")
            self.console.print(Text("sudo: senha incorreta. Tentativa registrada nos logs do sistema.", style="bold red"))
            return
        self.kernel.audit.record("SUDO", f"'{cred.name}' executou em MODO_KERNEL: {text}")
        self.console.print(Text(f"[sudo] {cred.mode} → MODO_KERNEL (executando como root)", style="bold magenta"))
        self.session = acc.credentials("root", via=cred.name)
        try:
            stop = self.onecmd(text)
        finally:
            self.session = cred
        self.console.print(Text(f"[sudo] retorno ao {cred.mode}", style="bold magenta"))
        return stop

    # ================================================================ permissões
    def do_chmod(self, arg):
        _, _, pos = parse_args(arg)
        if len(pos) < 2:
            raise UsageError("chmod <modo> <caminho>...  (ex.: chmod 750 arq | chmod g-w,o= arq)")
        for path in pos[1:]:
            node = self.mon.chmod(self.cred, path, self.cwd, pos[0])
            self._ok(f"{self.fs.path_of(node)}: {mode_string(node.mode, node.is_dir)} ({node.mode & 0o777:03o})")

    def do_chown(self, arg):
        _, _, pos = parse_args(arg)
        if len(pos) < 2:
            raise UsageError("chown <usuário>[:<grupo>] <caminho>...  (ou :<grupo> para trocar só o grupo)")
        user, _, group = pos[0].partition(":")
        acc = self.kernel.accounts
        for path in pos[1:]:
            node = self.mon.chown(self.cred, path, self.cwd, user or None, group or None)
            self._ok(f"{self.fs.path_of(node)}: {acc.user_name(node.uid)}:{acc.group_name(node.gid)}")

    def do_access_matrix(self, arg):
        _, _, pos = parse_args(arg)
        fs, acc, mon = self.fs, self.kernel.accounts, self.mon
        start = mon.walk(self.cred, pos[0] if pos else ".", self.cwd)
        nodes = [start] + (fs.sorted_children(start) if start.is_dir else [])
        nodes = nodes[:9]
        objects = [(fs.path_of(n), f"{mode_string(n.mode, n.is_dir)} {acc.user_name(n.uid)}:{acc.group_name(n.gid)}")
                   for n in nodes]
        users = [u.name for u in sorted(acc.users.values(), key=lambda u: u.uid)]
        rights = {(u, fs.path_of(n)): mon.effective(acc.credentials(u), n) for u in users for n in nodes}
        self.console.print(sec_render.render_matrix(objects, users, rights))

    # ================================================================ criptografia
    def _key(self, opts) -> str:
        return opts["--key"] if "--key" in opts else self.ask_secret("Chave: ", None)

    def do_encrypt_file(self, arg):
        _, opts, pos = parse_args(arg, options={"--key"}, aliases={"-k": "--key"})
        if len(pos) != 1:
            raise UsageError('encrypt_file <arquivo> --key "chave"')
        node = self.mon.encrypt_file(self.cred, pos[0], self.cwd, self._key(opts))
        path = self.fs.path_of(node)
        _, data = self.fs.blocks_of(node)
        self.console.print(Text(f"Arquivo '{path}' criptografado com sucesso.", style="bold green"))
        if data:
            raw = self.fs.volume.read_block(data[0], tag=f"verificação do bloco cifrado de '{path}'")
            cipher = raw[HEADER_SIZE:HEADER_SIZE + 12].hex().upper()
            self.console.print(f'Conteúdo gravado nos blocos físicos: "0x{cipher}... (Encrypted Ciphertext)"')
            self.console.print(Text(f"(bloco lógico {data[0]}: cabeçalho {raw[:8].decode()} + salt + nonce + HMAC "
                                    f"nos primeiros {HEADER_SIZE} bytes, depois o texto cifrado)", style="dim"))

    def do_decrypt_file(self, arg):
        _, opts, pos = parse_args(arg, options={"--key"}, aliases={"-k": "--key"})
        if len(pos) != 1:
            raise UsageError('decrypt_file <arquivo> --key "chave"')
        node = self.mon.decrypt_file(self.cred, pos[0], self.cwd, self._key(opts))
        self.console.print(Text(f"Arquivo '{self.fs.path_of(node)}' decifrado (HMAC conferido): conteúdo "
                                "gravado em claro novamente.", style="bold green"))

    # ================================================================ antivírus e integridade
    def do_antivirus_scan(self, arg):
        flags, _, pos = parse_args(arg, flags={"--repair", "--quarantine", "--all"})
        start = self.fs.resolve(pos[0] if pos else "/", self.cwd)
        report = self.kernel.antivirus.scan(start, repair="--repair" in flags, quarantine="--quarantine" in flags)
        self.console.print(sec_render.render_scan(report, verbose="--all" in flags))

    def _owner_of_block(self, block: int) -> str:
        fs = self.fs
        info = analyze(fs).blocks[block]
        if info.owner is not None:
            kind = {"index": "bloco de índice", "dir": "diretório", "data": "dados"}[info.role]
            return f"{kind} de '{fs.path_of(fs.inodes[info.owner])}'"
        return {"meta": f"metadados ({info.region})", "free": "bloco livre"}.get(info.role, info.role)

    def _block_arg(self, text: str) -> int:
        b = parse_int(text, "o bloco")
        if not 0 <= b < self.fs.num_blocks:
            raise UsageError(f"bloco inválido: use de 0 a {self.fs.num_blocks - 1}")
        return b

    def _target_block(self, pos: list[str], opts: dict, usage: str) -> int:
        """Bloco lógico indicado diretamente ou por --file <arquivo> [--part N] (1 = primeiro bloco de dados)."""
        if "--file" in opts:
            node = self.fs.resolve(opts["--file"], self.cwd)
            _, data = self.fs.blocks_of(node)
            part = parse_int(opts.get("--part", "1"), "--part")
            if not 1 <= part <= len(data):
                raise UsageError(f"'{opts['--file']}' tem {len(data)} bloco(s) de dados")
            return data[part - 1]
        if len(pos) != 1:
            raise UsageError(usage)
        return self._block_arg(pos[0])

    def _physical_location(self, block: int) -> tuple[int, int]:
        raid = self.kernel.raid
        return raid.locate(block) if raid is not None else (0, block)

    def do_block_dump(self, arg):
        flags, opts, pos = parse_args(arg, flags={"--physical"}, options={"--file", "--part"})
        b = self._target_block(pos, opts, "block_dump <bloco lógico> | --file <arq> [--part N] [--physical]")
        fs = self.fs
        if "--physical" in flags:
            disk, pblock = self._physical_location(b)
            data = self.kernel.disks[disk].read(pblock)
            where = f"{self.kernel.disks[disk].name}, bloco físico {pblock} (cópia física, sem passar pelo RAID)"
        else:
            data = fs.volume.read_block(b, tag="block_dump")
            where = "lido pelo volume"
        expected = fs.dev.hashes[b]
        ok = None if expected is None else sha256(data) == expected
        self.console.print(sec_render.render_dump(b, data, self._owner_of_block(b), where, ok))

    def do_block_tamper(self, arg):
        flags, opts, pos = parse_args(arg, flags={"--physical"}, options={"--text", "--file", "--part"},
                                      aliases={"-t": "--text"})
        b = self._target_block(pos, opts, 'block_tamper <bloco lógico> | --file <arq> [--part N] '
                                          '[--text "conteúdo injetado"] [--physical]')
        fs = self.fs
        payload = opts.get("--text", "<<CODIGO INJETADO @@REPLICAR@@>>").encode()
        tag = "ESCRITA DIRETA NÃO AUTORIZADA (ataque simulado)"
        if "--physical" in flags:
            disk, pblock = self._physical_location(b)
            current = self.kernel.disks[disk].read(pblock)
            self.kernel.volume.write_physical(disk, pblock, payload + current[len(payload):], b, tag)
            where = f"{self.kernel.disks[disk].name}, bloco físico {pblock}, sem passar pelo RAID"
        else:
            current = fs.volume.read_block(b, tag="ataque simulado: leitura")
            fs.volume.write_block(b, payload + current[len(payload):], tag=tag)
            where = "pelo volume (a redundância do RAID também foi atualizada)"
        self.console.print(Text(f"[ATAQUE SIMULADO] bloco lógico {b} ({self._owner_of_block(b)}) alterado "
                                f"diretamente no disco: {where}.", style="bold red"))
        self.console.print(Text("O sistema de arquivos não foi usado: o registro oficial de integridade NÃO "
                                "foi atualizado.", style="yellow"))

    # ================================================================ execução
    def do_exec(self, arg):
        _, _, pos = parse_args(arg)
        if len(pos) != 1:
            raise UsageError("exec <arquivo>")
        if SecurityCommands._exec_depth >= MAX_EXEC_DEPTH:
            raise FSError("execução aninhada demais")
        node, content = self.mon.load_program(self.cred, pos[0], self.cwd)
        path = self.fs.path_of(node)
        found = self.kernel.antivirus.scan_content(content)
        if found:
            self.kernel.audit.record("ANTIVIRUS", f"execução de '{path}' BLOQUEADA ({', '.join(found)}) "
                                                  f"para {self.cred.label}")
            self.console.print(Text(f"[BLOQUEADO] antivírus em tempo real: '{path}' contém a assinatura "
                                    f"{', '.join(found)}. Execução impedida e registrada no log.", style="bold red"))
            return
        self.console.print(Text(f"[EXEC] {path} como '{self.cred.name}' ({self.cred.mode})", style="bold magenta"))
        SecurityCommands._exec_depth += 1
        try:
            return self.run_lines(content.decode(errors="replace").splitlines(), echo_prefix="  + ")
        finally:
            SecurityCommands._exec_depth -= 1

    # ================================================================ auditoria
    def do_audit_log(self, arg):
        _, opts, _ = parse_args(arg, options={"--tail"}, aliases={"-n": "--tail"})
        n = parse_int(opts.get("--tail", "20"), "--tail")
        lines = self.mon.read(self.cred, LOG_PATH, self.cwd).decode(errors="replace").splitlines()[-n:]
        self.console.print(Text(f"[AUDITORIA] {LOG_PATH} — últimas {len(lines)} linhas", style="bold"))
        for line in lines:
            style = "red" if ("NEGADO" in line or "FALHA" in line or "ALERTA" in line or "BLOQUEADA" in line) else ""
            self.console.print(Text(line, style=style))

    def do_sec_trace(self, arg):
        _, _, pos = parse_args(arg)
        if pos:
            if pos[0] not in ("on", "off"):
                raise UsageError("sec_trace [on|off]")
            self.sec_trace = pos[0] == "on"
        self._ok(f"rastro das verificações de ACL: {'on' if self.sec_trace else 'off'}")

