"""Monitor de referência: todo acesso de usuário ao sistema de arquivos passa por aqui.

É o ponto único (e obrigatório) de verificação de permissões — o conceito clássico
de "reference monitor": nenhum caminho do modo usuário chega ao sistema de arquivos
sem que as credenciais sejam conferidas contra as permissões do objeto.

Regras aplicadas (POSIX):
  * percorrer um caminho exige x em cada diretório atravessado;
  * ler exige r; alterar o conteúdo exige w; executar exige r e x;
  * criar, apagar ou renomear uma entrada exige w e x no diretório pai;
  * listar um diretório exige r; entrar nele (cd) exige x;
  * chmod só pelo dono ou root; chown só pelo root.
"""

from ..fs.errors import FSError, IsADirError, NotADirError, NotFoundError
from ..fs.inode import FLAG_ENCRYPTED, Inode
from .acl import R, W, X, AccessDecision, AccessDenied, Credentials, PrivilegeError, decide, mode_string, parse_mode
from .crypto import CryptoError, decrypt, encrypt

DEFAULT_UMASK = 0o022


class EncryptedContent(FSError):
    """Leitura de arquivo cifrado sem a chave."""

    def __init__(self, path: str, blob: bytes):
        super().__init__(f"'{path}' está criptografado: informe --key para decifrar")
        self.path = path
        self.blob = blob


class ReferenceMonitor:
    def __init__(self, fs, accounts, audit):
        self.fs = fs
        self.accounts = accounts
        self.audit = audit
        self.decisions: list[AccessDecision] = []  # decisões da operação corrente (para o sec_trace)
        self.umask = DEFAULT_UMASK

    # ================================================================ verificação
    def _decision(self, cred: Credentials, inode: Inode, want: int, path: str) -> AccessDecision:
        return decide(cred, inode, want, path, self.accounts.user_name(inode.uid),
                      self.accounts.group_name(inode.gid))

    def check(self, cred: Credentials, inode: Inode, want: int, path: str | None = None) -> AccessDecision:
        d = self._decision(cred, inode, want, path or self.fs.path_of(inode))
        self.decisions.append(d)
        if not d.allowed:
            self.audit.record("ACESSO", f"NEGADO {d.action} em '{d.path}' para {cred.label} (uid {cred.uid}); "
                                        f"objeto {mode_string(d.mode, d.is_dir)} {d.owner}:{d.group}, "
                                        f"classe aplicada: {d.applied}")
            raise AccessDenied(d)
        return d

    def require_root(self, cred: Credentials, operation: str) -> None:
        if not cred.is_root:
            self.audit.record("PRIVILEGIO", f"NEGADO '{operation}' para {cred.label}: operação do MODO_KERNEL "
                                            "pedida em MODO_USUARIO")
            raise PrivilegeError(operation, cred)

    def walk(self, cred: Credentials, path: str, cwd: int) -> Inode:
        """Resolve o caminho exigindo permissão x em cada diretório atravessado."""
        fs = self.fs
        node = fs.root if path.startswith("/") else fs.inodes[cwd]
        for part in path.split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                node = fs.inodes[node.parent] if node.parent is not None else node
                continue
            if not node.is_dir:
                raise NotADirError(f"'{fs.path_of(node)}' não é um diretório")
            self.check(cred, node, X)
            if part not in node.children:
                raise NotFoundError(f"caminho não encontrado: '{path}'")
            node = fs.inodes[node.children[part]]
        return node

    def walk_parent(self, cred: Credentials, path: str, cwd: int) -> tuple[Inode, str]:
        stripped = path.rstrip("/")
        if not stripped:
            raise FSError("operação inválida sobre o diretório raiz '/'")
        head, _, name = stripped.rpartition("/")
        parent = self.walk(cred, head or ("/" if stripped.startswith("/") else "."), cwd)
        if not parent.is_dir:
            raise NotADirError(f"'{self.fs.path_of(parent)}' não é um diretório")
        return parent, name

    def effective(self, cred: Credentials, inode: Inode) -> str:
        """Direitos efetivos (rwx) de um usuário sobre o objeto, considerando o caminho até ele."""
        node = inode
        while node.parent is not None:
            node = self.fs.inodes[node.parent]
            if not self._decision(cred, node, X, "").allowed:
                return "---"
        return "".join(c if self._decision(cred, inode, bit, "").allowed else "-"
                       for c, bit in (("r", R), ("w", W), ("x", X)))

    def can(self, cred: Credentials, inode: Inode, want: int) -> bool:
        return self._decision(cred, inode, want, "").allowed

    # ================================================================ consultas
    def stat(self, cred, path, cwd) -> Inode:
        return self.walk(cred, path, cwd)

    def chdir(self, cred, path, cwd) -> Inode:
        node = self.walk(cred, path, cwd)
        if not node.is_dir:
            raise NotADirError(f"'{path}' não é um diretório")
        self.check(cred, node, X)
        return node

    def listdir(self, cred, path, cwd) -> list[Inode]:
        node = self.walk(cred, path, cwd)
        if not node.is_dir:
            return [node]
        self.check(cred, node, R)
        return self.fs.sorted_children(node)

    def read(self, cred, path, cwd, key: str | None = None) -> bytes:
        node = self.walk(cred, path, cwd)
        if node.is_dir:
            raise IsADirError(f"'{path}' é um diretório")
        self.check(cred, node, R)
        data = self.fs.read(path, cwd)
        if not node.encrypted:
            return data
        if key is None:
            raise EncryptedContent(self.fs.path_of(node), data)
        return self._decrypt(cred, node, data, key)

    def _decrypt(self, cred, node: Inode, blob: bytes, key: str) -> bytes:
        try:
            return decrypt(blob, key)
        except CryptoError:
            self.audit.record("CRIPTO", f"falha ao decifrar '{self.fs.path_of(node)}' por {cred.label}: "
                                        "chave incorreta ou conteúdo adulterado")
            raise

    # ================================================================ alterações
    def create(self, cred, path, cwd, data: bytes = b"", key: str | None = None) -> Inode:
        parent, _ = self.walk_parent(cred, path, cwd)
        self.check(cred, parent, W | X)
        flags = 0
        if key is not None:
            data, flags = encrypt(data, key), FLAG_ENCRYPTED
        return self.fs.create(path, data, cwd, uid=cred.uid, gid=cred.gid,
                              mode=0o666 & ~self.umask, flags=flags)

    def write(self, cred, path, cwd, data: bytes, key: str | None = None, append: bool = False) -> Inode:
        node = self.walk(cred, path, cwd)
        if node.is_dir:
            raise IsADirError(f"'{path}' é um diretório")
        self.check(cred, node, W)
        if node.encrypted:
            if key is None:
                raise FSError(f"'{path}' está criptografado: informe --key para alterá-lo")
            old = self._decrypt(cred, node, self.fs.read(path, cwd), key)
            return self.fs.write(path, encrypt(old + data if append else data, key), cwd)
        return self.fs.append(path, data, cwd) if append else self.fs.write(path, data, cwd)

    def mkdir(self, cred, path, cwd, parents: bool = False) -> Inode:
        mode = 0o777 & ~self.umask
        if not parents:
            parent, _ = self.walk_parent(cred, path, cwd)
            self.check(cred, parent, W | X)
            return self.fs.mkdir(path, cwd, uid=cred.uid, gid=cred.gid, mode=mode)
        node = self.fs.root if path.startswith("/") else self.fs.inodes[cwd]
        for part in [p for p in path.split("/") if p not in ("", ".")]:
            if part == "..":
                node = self.fs.inodes[node.parent] if node.parent is not None else node
                continue
            self.check(cred, node, X)
            if part in node.children:
                node = self.fs.inodes[node.children[part]]
                if not node.is_dir:
                    raise NotADirError(f"'{self.fs.path_of(node)}' existe e não é um diretório")
                continue
            self.check(cred, node, W | X)
            node = self.fs.mkdir(self.fs.path_of(node).rstrip("/") + "/" + part,
                                 uid=cred.uid, gid=cred.gid, mode=mode)
        return node

    def remove(self, cred, path, cwd, recursive: bool = False) -> int:
        node = self.walk(cred, path, cwd)
        if node.parent is not None:
            self.check(cred, self.fs.inodes[node.parent], W | X)
        if node.is_dir and recursive:
            for d in self.fs.walk(node):
                if d.is_dir:
                    self.check(cred, d, R | W | X)
        return self.fs.remove(path, cwd, recursive)

    def rmdir(self, cred, path, cwd) -> None:
        node = self.walk(cred, path, cwd)
        if node.parent is not None:
            self.check(cred, self.fs.inodes[node.parent], W | X)
        self.fs.rmdir(path, cwd)

    def move(self, cred, src, dst, cwd) -> Inode:
        node = self.walk(cred, src, cwd)
        if node.parent is not None:
            self.check(cred, self.fs.inodes[node.parent], W | X)
        try:
            target = self.walk(cred, dst, cwd)
        except NotFoundError:
            target = None
        dst_parent = target if target is not None and target.is_dir else self.walk_parent(cred, dst, cwd)[0]
        self.check(cred, dst_parent, W | X)
        return self.fs.move(src, dst, cwd)

    def chmod(self, cred, path, cwd, mode_text: str) -> Inode:
        node = self.walk(cred, path, cwd)
        if not cred.is_root and cred.uid != node.uid:
            d = self._decision(cred, node, W, self.fs.path_of(node))
            d.allowed = False
            self.audit.record("PERMISSAO", f"NEGADO chmod em '{d.path}' para {cred.label}: não é o proprietário")
            raise AccessDenied(d, f"somente o proprietário ('{d.owner}') ou o root pode alterar as "
                                  f"permissões de '{d.path}'")
        old = node.mode
        node = self.fs.set_attr(path, cwd, mode=parse_mode(mode_text, node.mode))
        self.audit.record("PERMISSAO", f"chmod '{self.fs.path_of(node)}': {mode_string(old)[1:]} → "
                                       f"{mode_string(node.mode)[1:]} por {cred.label}")
        return node

    def chown(self, cred, path, cwd, user: str | None, group: str | None) -> Inode:
        self.require_root(cred, "chown")
        node = self.walk(cred, path, cwd)
        uid = self.accounts.user(user).uid if user else None
        gid = self.accounts.group(group).gid if group else None
        node = self.fs.set_attr(path, cwd, uid=uid, gid=gid)
        self.audit.record("PERMISSAO", f"chown '{self.fs.path_of(node)}' → "
                                       f"{self.accounts.user_name(node.uid)}:{self.accounts.group_name(node.gid)} "
                                       f"por {cred.label}")
        return node

    def encrypt_file(self, cred, path, cwd, key: str) -> Inode:
        node = self.walk(cred, path, cwd)
        if node.is_dir:
            raise IsADirError(f"'{path}' é um diretório")
        self.check(cred, node, R | W)
        if node.encrypted:
            raise FSError(f"'{path}' já está criptografado")
        plain = self.fs.read(path, cwd)
        with self.fs.transaction():
            self.fs.write(path, encrypt(plain, key), cwd)
            node = self.fs.set_attr(path, cwd, flags=node.flags | FLAG_ENCRYPTED)
        self.audit.record("CRIPTO", f"'{self.fs.path_of(node)}' criptografado por {cred.label}")
        return node

    def decrypt_file(self, cred, path, cwd, key: str) -> Inode:
        node = self.walk(cred, path, cwd)
        self.check(cred, node, R | W)
        if not node.encrypted:
            raise FSError(f"'{path}' não está criptografado")
        plain = self._decrypt(cred, node, self.fs.read(path, cwd), key)
        with self.fs.transaction():
            self.fs.write(path, plain, cwd)
            node = self.fs.set_attr(path, cwd, flags=node.flags & ~FLAG_ENCRYPTED)
        self.audit.record("CRIPTO", f"'{self.fs.path_of(node)}' decifrado por {cred.label}")
        return node

    def load_program(self, cred, path, cwd) -> tuple[Inode, bytes]:
        """Para executar um arquivo: exige r e x (o root precisa de ao menos um bit x)."""
        node = self.walk(cred, path, cwd)
        if node.is_dir:
            raise IsADirError(f"'{path}' é um diretório")
        self.check(cred, node, R | X)
        if node.encrypted:
            raise FSError(f"'{path}' está criptografado e não pode ser executado")
        return node, self.fs.read(path, cwd)
