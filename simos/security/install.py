"""Instalação do sistema base logo após a formatação (como o instalador de uma distribuição).

    /etc/passwd, /etc/group, /etc/shadow    contas (root, grupos admin e users)
    /etc/assinaturas.db                     base de assinaturas do antivírus
    /home                                   diretórios pessoais
    /root                                   diretório do administrador (700)
    /var/log/seguranca.log                  log de auditoria (640 root:admin)
"""

from .accounts import Accounts, Group, User
from .antivirus import DEFAULT_SIGNATURES, SIGNATURES_PATH
from .audit import LOG_PATH
from .crypto import hash_password

SYSTEM_GROUPS = [("root", 0), ("admin", 10), ("users", 100)]


def install_base_system(fs, root_password: str) -> Accounts:
    with fs.transaction():
        for path, mode in (("/etc", 0o755), ("/home", 0o755), ("/root", 0o700), ("/var", 0o755),
                           ("/var/log", 0o755)):
            fs.mkdir(path, mode=mode)
        accounts = Accounts(fs)
        for name, gid in SYSTEM_GROUPS:
            accounts.groups[name] = Group(name, gid, ["root"] if name == "admin" else [])
        accounts.users["root"] = User("root", 0, 0, "Administrador do sistema", "/root")
        accounts.shadow["root"] = hash_password(root_password)
        accounts.save()
        fs.create(SIGNATURES_PATH, DEFAULT_SIGNATURES.encode(), mode=0o644)
        fs.create(LOG_PATH, b"", mode=0o640, gid=10)
    return accounts
