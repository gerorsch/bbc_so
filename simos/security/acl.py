"""Credenciais, modos de execução e controle de acesso rwx (proprietário / grupo / outros).

Cada objeto do sistema de arquivos tem dono (uid), grupo (gid) e 9 bits de permissão:

      proprietário  grupo  outros
        r w x       r w x  r w x        ex.: rwxr-x--- = 750

Regra (POSIX): se o usuário é o dono, valem só os bits do dono; senão, se pertence
ao grupo do objeto, valem os bits do grupo; senão, os bits de "outros". O root
(uid 0, MODO_KERNEL) ignora r/w e precisa de ao menos um bit x para executar arquivos.
"""

from dataclasses import dataclass, field

from ..fs.errors import FSError

R, W, X = 4, 2, 1
ROOT_UID = 0
KERNEL_MODE, USER_MODE = "MODO_KERNEL", "MODO_USUARIO"

ACTIONS = {R: "LEITURA", W: "ESCRITA", X: "EXECUÇÃO/ACESSO"}


@dataclass(frozen=True)
class Credentials:
    uid: int
    gid: int
    name: str
    group_name: str
    groups: frozenset[int] = field(default_factory=frozenset)  # grupos (primário + suplementares)
    via: str | None = None  # usuário real quando elevado por sudo

    @property
    def is_root(self) -> bool:
        return self.uid == ROOT_UID

    @property
    def mode(self) -> str:
        return KERNEL_MODE if self.is_root else USER_MODE

    def in_group(self, gid: int) -> bool:
        return gid == self.gid or gid in self.groups

    @property
    def label(self) -> str:
        return f"{self.name} (via sudo por {self.via})" if self.via else self.name


KERNEL = Credentials(ROOT_UID, 0, "kernel", "root", frozenset({0}))


def mode_string(mode: int, is_dir: bool = False) -> str:
    bits = ""
    for shift in (6, 3, 0):
        part = (mode >> shift) & 7
        bits += ("r" if part & R else "-") + ("w" if part & W else "-") + ("x" if part & X else "-")
    return ("d" if is_dir else "-") + bits


def parse_mode(text: str, current: int) -> int:
    """Aceita octal (750) ou simbólico (u+x, g-w, o=r, a+rx, ug+rw)."""
    if text.isdigit():
        if any(c not in "01234567" for c in text) or len(text) > 4:
            raise FSError(f"modo octal inválido: '{text}'")
        return int(text, 8)
    mode = current
    for clause in text.split(","):
        who, op, perms = "", "", ""
        for i, c in enumerate(clause):
            if c in "+-=":
                who, op, perms = clause[:i], c, clause[i + 1:]
                break
        if not op or any(c not in "ugoa" for c in who) or any(c not in "rwx" for c in perms):
            raise FSError(f"modo inválido: '{text}' (use octal como 750 ou simbólico como u+x,g-w)")
        who = who or "a"
        if "a" in who:
            who = "ugo"
        bits = (R if "r" in perms else 0) | (W if "w" in perms else 0) | (X if "x" in perms else 0)
        for w in who:
            shift = {"u": 6, "g": 3, "o": 0}[w]
            if op == "+":
                mode |= bits << shift
            elif op == "-":
                mode &= ~(bits << shift)
            else:
                mode = (mode & ~(7 << shift)) | (bits << shift)
    return mode


@dataclass
class AccessDecision:
    path: str
    owner: str
    group: str
    mode: int
    is_dir: bool
    want: int
    user: Credentials
    applied: str  # "proprietário" | "grupo" | "outros" | "root"
    allowed: bool

    @property
    def action(self) -> str:
        return " + ".join(ACTIONS[b] for b in (R, W, X) if self.want & b)

    @property
    def class_bits(self) -> str:
        """Os 3 bits da classe que decidiu o acesso (ex.: 'r-x')."""
        if self.applied == "root":
            return "rwx"
        shift = {"proprietário": 6, "grupo": 3, "outros": 0}[self.applied]
        part = (self.mode >> shift) & 7
        return ("r" if part & R else "-") + ("w" if part & W else "-") + ("x" if part & X else "-")


def decide(cred: Credentials, inode, want: int, path: str, owner: str, group: str) -> AccessDecision:
    if cred.is_root:
        allowed = not (want & X) or inode.is_dir or bool(inode.mode & 0o111)
        applied = "root"
    else:
        if cred.uid == inode.uid:
            applied, bits = "proprietário", (inode.mode >> 6) & 7
        elif cred.in_group(inode.gid):
            applied, bits = "grupo", (inode.mode >> 3) & 7
        else:
            applied, bits = "outros", inode.mode & 7
        allowed = (bits & want) == want
    return AccessDecision(path, owner, group, inode.mode, inode.is_dir, want, cred, applied, allowed)


class AccessDenied(FSError):
    """Permissão negada pela verificação de ACL."""

    def __init__(self, decision: AccessDecision, reason: str | None = None):
        self.decision = decision
        verb = {R: "leitura", W: "escrita", X: "execução/acesso"}
        what = " e ".join(verb[b] for b in (R, W, X) if decision.want & b)
        super().__init__(reason or f"o usuário '{decision.user.name}' não possui permissão de {what} "
                                   f"no objeto '{decision.path}'")


class PrivilegeError(FSError):
    """Operação privilegiada (MODO_KERNEL) pedida em MODO_USUARIO."""

    def __init__(self, operation: str, cred: Credentials):
        self.operation = operation
        self.cred = cred
        super().__init__(f"'{operation}' é uma operação privilegiada do {KERNEL_MODE}; o usuário "
                         f"'{cred.name}' está em {USER_MODE}. Use 'sudo {operation} ...' "
                         "(exige pertencer ao grupo admin)")
