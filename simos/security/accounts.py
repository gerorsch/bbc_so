"""Usuários e grupos, guardados como arquivos do próprio sistema de arquivos simulado.

    /etc/passwd   nome:x:uid:gid:descrição:home         (644 — todos leem)
    /etc/group    nome:x:gid:membro1,membro2            (644)
    /etc/shadow   nome:$pbkdf2-sha256$iter$salt$hash    (600 — só o root)

O kernel lê e grava esses arquivos com credenciais de kernel (as leituras e
gravações viram E/S nos discos, como qualquer outro arquivo).
"""

import re
from dataclasses import dataclass, field

from ..fs.errors import AlreadyExistsError, FSError, NotFoundError
from .acl import ROOT_UID, Credentials
from .crypto import hash_password, verify_password

PASSWD, GROUP, SHADOW = "/etc/passwd", "/etc/group", "/etc/shadow"
ADMIN_GROUP = "admin"  # membros podem usar sudo
FIRST_UID, FIRST_GID = 1000, 1000
_NAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,15}$")


@dataclass
class User:
    name: str
    uid: int
    gid: int
    gecos: str = ""
    home: str = "/"


@dataclass
class Group:
    name: str
    gid: int
    members: list[str] = field(default_factory=list)


def check_name(name: str, what: str) -> None:
    if not _NAME_RE.match(name):
        raise FSError(f"nome de {what} inválido: '{name}' (minúsculas, dígitos, '_' ou '-'; até 16 caracteres)")


class Accounts:
    def __init__(self, fs):
        self.fs = fs
        self.users: dict[str, User] = {}
        self.groups: dict[str, Group] = {}
        self.shadow: dict[str, str] = {}

    # ================================================================ arquivos
    def _read(self, path: str) -> list[list[str]]:
        if not self.fs.exists(path):
            return []
        text = self.fs.read(path).decode(errors="replace")
        return [line.split(":") for line in text.splitlines() if line and not line.startswith("#")]

    def load(self) -> None:
        self.users = {f[0]: User(f[0], int(f[2]), int(f[3]), f[4], f[5])
                      for f in self._read(PASSWD) if len(f) >= 6}
        self.groups = {f[0]: Group(f[0], int(f[2]), [m for m in f[3].split(",") if m])
                       for f in self._read(GROUP) if len(f) >= 4}
        self.shadow = {f[0]: ":".join(f[1:]) for f in self._read(SHADOW) if len(f) >= 2}

    def _render(self) -> dict[str, tuple[bytes, int]]:
        passwd = "".join(f"{u.name}:x:{u.uid}:{u.gid}:{u.gecos}:{u.home}\n"
                         for u in sorted(self.users.values(), key=lambda u: u.uid))
        group = "".join(f"{g.name}:x:{g.gid}:{','.join(g.members)}\n"
                        for g in sorted(self.groups.values(), key=lambda g: g.gid))
        shadow = "".join(f"{name}:{h}\n" for name, h in sorted(self.shadow.items()))
        return {PASSWD: (passwd.encode(), 0o644), GROUP: (group.encode(), 0o644),
                SHADOW: (shadow.encode(), 0o600)}

    def save(self) -> None:
        """Regrava /etc/passwd, /etc/group e /etc/shadow (só os que mudaram)."""
        with self.fs.transaction():
            for path, (data, mode) in self._render().items():
                if not self.fs.exists(path):
                    self.fs.create(path, data, mode=mode)
                elif self.fs.read(path) != data:
                    self.fs.write(path, data)

    # ================================================================ consultas
    def user(self, name: str) -> User:
        if name not in self.users:
            raise NotFoundError(f"usuário inexistente: '{name}'")
        return self.users[name]

    def group(self, name: str) -> Group:
        if name not in self.groups:
            raise NotFoundError(f"grupo inexistente: '{name}'")
        return self.groups[name]

    def user_name(self, uid: int) -> str:
        return next((u.name for u in self.users.values() if u.uid == uid), str(uid))

    def group_name(self, gid: int) -> str:
        return next((g.name for g in self.groups.values() if g.gid == gid), str(gid))

    def gids_of(self, name: str) -> set[int]:
        user = self.user(name)
        return {user.gid} | {g.gid for g in self.groups.values() if name in g.members}

    def credentials(self, name: str, via: str | None = None) -> Credentials:
        user = self.user(name)
        return Credentials(user.uid, user.gid, user.name, self.group_name(user.gid),
                           frozenset(self.gids_of(name)), via)

    def is_admin(self, name: str) -> bool:
        admin = self.groups.get(ADMIN_GROUP)
        return self.user(name).uid == ROOT_UID or bool(admin and admin.gid in self.gids_of(name))

    def authenticate(self, name: str, password: str) -> bool:
        stored = self.shadow.get(name)
        return name in self.users and stored is not None and verify_password(password, stored)

    # ================================================================ alterações
    def add_group(self, name: str, gid: int | None = None) -> Group:
        check_name(name, "grupo")
        if name in self.groups:
            raise AlreadyExistsError(f"o grupo '{name}' já existe")
        used = {g.gid for g in self.groups.values()}
        gid = gid if gid is not None else max([FIRST_GID - 1, *[g for g in used if g >= FIRST_GID]]) + 1
        group = Group(name, gid)
        self.groups[name] = group
        return group

    def del_group(self, name: str) -> None:
        group = self.group(name)
        if any(u.gid == group.gid for u in self.users.values()):
            raise FSError(f"o grupo '{name}' é o grupo primário de algum usuário")
        if group.gid < FIRST_GID:
            raise FSError(f"o grupo '{name}' é um grupo do sistema")
        del self.groups[name]

    def add_user(self, name: str, password: str, group: str | None = None, extra: list[str] = (),
                 gecos: str = "", uid: int | None = None) -> User:
        check_name(name, "usuário")
        if name in self.users:
            raise AlreadyExistsError(f"o usuário '{name}' já existe")
        if not password:
            raise FSError("a senha não pode ser vazia")
        for g in extra:
            self.group(g)
        if group is None:  # grupo pessoal com o nome do usuário
            group = name
            if group not in self.groups:
                self.add_group(group)
        primary = self.group(group)
        used = {u.uid for u in self.users.values()}
        uid = uid if uid is not None else max([FIRST_UID - 1, *[u for u in used if u >= FIRST_UID]]) + 1
        home = "/root" if uid == ROOT_UID else f"/home/{name}"
        user = User(name, uid, primary.gid, gecos, home)
        self.users[name] = user
        self.shadow[name] = hash_password(password)
        for g in extra:
            self.add_member(name, g)
        return user

    def del_user(self, name: str) -> User:
        user = self.user(name)
        if user.uid == ROOT_UID:
            raise FSError("não é possível remover o root")
        del self.users[name]
        self.shadow.pop(name, None)
        for g in self.groups.values():
            if name in g.members:
                g.members.remove(name)
        return user

    def add_member(self, name: str, group: str) -> None:
        self.user(name)
        g = self.group(group)
        if name not in g.members:
            g.members.append(name)

    def remove_member(self, name: str, group: str) -> None:
        g = self.group(group)
        if name in g.members:
            g.members.remove(name)

    def set_password(self, name: str, password: str) -> None:
        self.user(name)
        if not password:
            raise FSError("a senha não pode ser vazia")
        self.shadow[name] = hash_password(password)
