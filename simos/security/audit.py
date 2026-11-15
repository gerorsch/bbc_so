"""Log de auditoria de segurança: /var/log/seguranca.log (640 root:admin).

Registra autenticações, uso de sudo, acessos e operações negadas, mudanças de
contas e permissões, criptografia e alertas de integridade/antivírus. O arquivo
é gravado pelo kernel no próprio sistema de arquivos e é rotacionado (mantém só
as linhas mais recentes) para não encher o disco.
"""

import time

from ..fs.errors import FSError

LOG_PATH = "/var/log/seguranca.log"
LOG_MAX = 3 * 1024  # acima disso, rotaciona
LOG_KEEP = 2 * 1024  # bytes mais recentes mantidos na rotação


class AuditLog:
    def __init__(self, fs):
        self.fs = fs
        self.lost = 0  # registros que não couberam no disco

    def record(self, category: str, message: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{category}] {message}\n".encode()
        try:
            if not self.fs.exists(LOG_PATH):
                return
            size = self.fs.resolve(LOG_PATH).size
            if size + len(line) > LOG_MAX:
                old = self.fs.read(LOG_PATH)
                cut = old[-LOG_KEEP:]
                cut = cut[cut.find(b"\n") + 1:] if b"\n" in cut else cut
                self.fs.write(LOG_PATH, b"# ... (log rotacionado)\n" + cut + line)
            else:
                self.fs.append(LOG_PATH, line)
        except FSError:
            self.lost += 1

    def tail(self, n: int) -> list[str]:
        if not self.fs.exists(LOG_PATH):
            return []
        return self.fs.read(LOG_PATH).decode(errors="replace").splitlines()[-n:]
