"""Antivírus simulado: auditoria de integridade dos blocos e busca de assinaturas maliciosas.

Duas verificações independentes:
  1. Integridade: o SHA-256 de cada bloco em uso é comparado com o registro oficial
     (tabela de integridade). Divergência = o bloco foi alterado por fora do sistema
     de arquivos (escrita direta no disco). Superbloco e tabela de integridade têm
     checksum próprio. Com redundância (RAID 1/4/5) o bloco pode ser recuperado.
  2. Assinaturas: o conteúdo dos arquivos (não cifrados) é comparado com a base de
     assinaturas em /etc/assinaturas.db (padrões de texto ou bytes em hex).
     Arquivos cifrados não têm o conteúdo inspecionado, mas a integridade é conferida.
"""

from dataclasses import dataclass, field

from ..fs.errors import CorruptImageError, FSError
from ..fs.integrity import decode_registry, sha256
from ..fs.layout import Layout

SIGNATURES_PATH = "/etc/assinaturas.db"
QUARANTINE_DIR = "/quarentena"

_DEFAULT_PATTERNS = [
    ("EICAR-Test-File", b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"),
    ("SimOS.Worm.Replicador", b"@@REPLICAR@@"),
    ("SimOS.Trojan.Backdoor", bytes.fromhex("deadbeefcafebabe")),
    ("Script.Destrutivo", b"rm -r -f /*"),
]
# Os padrões ficam codificados em hex: assim a própria base não "contém" os vírus que descreve.
DEFAULT_SIGNATURES = (
    "# Base de assinaturas do antivírus simulado do SimOS\n"
    "# formato: nome;tipo;padrão     (tipo = hex ou texto)\n"
    + "".join(f"{name};hex;{pattern.hex()}\n" for name, pattern in _DEFAULT_PATTERNS)
)


@dataclass
class Signature:
    name: str
    pattern: bytes


@dataclass
class ObjectResult:
    path: str
    kind: str  # "arquivo" | "diretório" | "metadados"
    blocks: int = 0
    encrypted: bool = False
    bad_blocks: list[int] = field(default_factory=list)
    healed_blocks: list[int] = field(default_factory=list)
    signatures: list[str] = field(default_factory=list)
    quarantined: str | None = None
    repair_failed: bool = False  # pediu correção, mas não havia cópia íntegra
    quarantine_error: str | None = None

    @property
    def clean(self) -> bool:
        return not self.bad_blocks and not self.signatures


@dataclass
class ScanReport:
    start: str
    results: list[ObjectResult]
    blocks_checked: int
    signatures_loaded: int
    files: int

    @property
    def alerts(self) -> list[ObjectResult]:
        return [r for r in self.results if not r.clean or r.healed_blocks]


def parse_signatures(text: str) -> list[Signature]:
    sigs = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(";", 2)
        if len(parts) != 3:
            continue
        name, kind, pattern = parts
        try:
            raw = bytes.fromhex(pattern) if kind == "hex" else pattern.encode()
        except ValueError:
            continue
        if raw:
            sigs.append(Signature(name, raw))
    return sigs


class Antivirus:
    def __init__(self, fs, audit, monitor):
        self.fs = fs
        self.audit = audit
        self.monitor = monitor

    def signatures(self) -> list[Signature]:
        if not self.fs.exists(SIGNATURES_PATH):
            return []
        return parse_signatures(self.fs.read(SIGNATURES_PATH).decode(errors="replace"))

    @staticmethod
    def match(data: bytes, sigs: list[Signature]) -> list[str]:
        return [s.name for s in sigs if s.pattern in data]

    # ---------- integridade ----------
    def _check_blocks(self, blocks: list[int], result: ObjectResult, repair: bool) -> dict[int, bytes]:
        """Lê os blocos direto do volume e compara com o registro. Devolve o conteúdo (corrigido, se possível)."""
        fs, volume = self.fs, self.fs.volume
        contents = {}
        for b in blocks:
            data = volume.read_block(b, tag=f"antivírus: {result.path}")
            expected = fs.dev.hashes[b]
            result.blocks += 1
            if expected is not None and sha256(data) != expected:
                healed = None
                if repair:
                    healed = next((alt for alt in volume.alternatives(b, f"antivírus: {result.path}")
                                   if sha256(alt) == expected), None)
                if healed is not None:
                    volume.repair_block(b, healed, tag=f"antivírus: correção de {result.path}")
                    result.healed_blocks.append(b)
                    data = healed
                else:
                    result.bad_blocks.append(b)
                    result.repair_failed = repair
            contents[b] = data
        return contents

    def _check_metadata(self, repair: bool) -> list[ObjectResult]:
        fs, L = self.fs, self.fs.layout
        results = []
        sb = ObjectResult("superbloco", "metadados", blocks=1)
        try:
            Layout.decode_superblock(fs.volume.read_block(0, tag="antivírus: superbloco"))
        except CorruptImageError:
            sb.bad_blocks.append(0)
        results.append(sb)
        table = ObjectResult("tabela de integridade", "metadados")
        raw = [fs.volume.read_block(b, tag="antivírus: tabela de integridade")
               for b in range(L.integrity_start, L.data_start)]
        table.blocks = len(raw)
        try:
            decode_registry(raw, L)
        except CorruptImageError:
            table.bad_blocks.extend(range(L.integrity_start, L.data_start))
        results.append(table)
        for name, start, end in (("bitmap", L.bitmap_start, L.fat_start), ("tabela FAT", L.fat_start, L.itable_start),
                                 ("tabela de i-nodes", L.itable_start, L.integrity_start)):
            if start < end:
                r = ObjectResult(name, "metadados")
                self._check_blocks(list(range(start, end)), r, repair)
                results.append(r)
        return results

    # ---------- varredura ----------
    def scan(self, start, repair: bool = False, quarantine: bool = False) -> ScanReport:
        fs = self.fs
        sigs = self.signatures()
        results = self._check_metadata(repair) if start.parent is None else []
        files = 0
        for node in list(fs.walk(start)):
            path = fs.path_of(node)
            meta, data_blocks = fs.blocks_of(node)
            # O swap (Etapa 4) guarda páginas cifradas: só a integridade dos blocos é conferida.
            r = ObjectResult(path, "diretório" if node.is_dir else "arquivo",
                             encrypted=node.encrypted or node.is_swap)
            contents = self._check_blocks(meta + data_blocks, r, repair)
            if not node.is_dir:
                files += 1
                if not r.encrypted and not r.bad_blocks and path != SIGNATURES_PATH:
                    body = b"".join(contents[b] for b in data_blocks)[:node.size]
                    r.signatures = self.match(body, sigs)
            results.append(r)

        for r in results:
            if r.bad_blocks:
                self.audit.record("ANTIVIRUS", f"ALERTA integridade em {r.path}: blocos {r.bad_blocks} com hash "
                                               "diferente do registro oficial (modificação direta no disco)")
            if r.healed_blocks:
                self.audit.record("ANTIVIRUS", f"{r.path}: blocos {r.healed_blocks} recuperados da redundância")
            if r.signatures:
                self.audit.record("ANTIVIRUS", f"ALERTA assinatura em {r.path}: {', '.join(r.signatures)}")
        if quarantine:
            for r in results:
                if r.signatures and r.kind == "arquivo" and not r.path.startswith(QUARANTINE_DIR + "/"):
                    try:
                        r.quarantined = self._quarantine(r.path)
                    except FSError as e:  # ex.: executável de um processo em execução
                        r.quarantine_error = str(e)
                        self.audit.record("ANTIVIRUS", f"{r.path} NÃO foi para a quarentena: {e}")
        self.audit.record("ANTIVIRUS", f"varredura de {fs.path_of(start)}: {files} arquivos, "
                                       f"{sum(r.blocks for r in results)} blocos, "
                                       f"{sum(1 for r in results if not r.clean)} alerta(s)")
        return ScanReport(fs.path_of(start), results, sum(r.blocks for r in results), len(sigs), files)

    def _quarantine(self, path: str) -> str:
        """Move o arquivo infectado para /quarentena e tira todas as permissões (000, dono root)."""
        fs = self.fs
        with fs.transaction():
            if not fs.exists(QUARANTINE_DIR):
                fs.mkdir(QUARANTINE_DIR, mode=0o700)
            base = path.rstrip("/").rpartition("/")[2]
            name, n = base, 1
            while fs.exists(f"{QUARANTINE_DIR}/{name}"):
                n += 1
                name = f"{base}.{n}"
            dest = f"{QUARANTINE_DIR}/{name}"
            fs.move(path, dest)
            fs.set_attr(dest, mode=0o000, uid=0, gid=0)
        self.audit.record("ANTIVIRUS", f"{path} movido para a quarentena ({dest}, permissões 000)")
        return dest

    def scan_content(self, data: bytes) -> list[str]:
        """Verificação em tempo real (antes de executar um arquivo)."""
        try:
            return self.match(data, self.signatures())
        except FSError:
            return []
