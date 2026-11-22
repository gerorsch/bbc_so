"""Exibição da segurança: verificação de ACL, antivírus, matriz de acesso e dump de blocos."""

from rich import box
from rich.console import Group
from rich.table import Table
from rich.text import Text

from .acl import AccessDecision, Credentials, mode_string
from .antivirus import QUARANTINE_DIR, ScanReport

RIGHT_STYLE = {"r": "green", "w": "yellow", "x": "cyan", "-": "grey35"}


def render_acl_check(d: AccessDecision, reason: str | None = None) -> Group:
    """Painel do Exemplo 3.1 (verificação de ACL)."""
    user_groups = d.user.group_name
    lines = [
        Text("[SISTEMA DE SEGURANÇA - VERIFICAÇÃO DE ACL]", style="bold"),
        Text(f"Objeto      : {d.path}"),
        Text(f"Proprietário: {d.owner} (Grupo: {d.group})"),
        Text(f"Permissões  : {mode_string(d.mode, d.is_dir)[1:]} ({d.mode & 0o777:03o})"),
        Text(f"Ação Pedida : {d.action} por '{d.user.label}' (Grupo: {user_groups})"),
        Text(f"Regra       : classe '{d.applied}' → {d.class_bits}", style="dim"),
        Text(""),
    ]
    if d.allowed:
        lines.append(Text("[PERMITIDO]", style="bold green"))
    else:
        verdict = Text("[NEGADO]", style="bold red")
        verdict.append(f": {reason or _denial_text(d)}")
        lines.append(verdict)
        lines.append(Text("Tentativa não autorizada registrada nos logs do sistema.", style="yellow"))
    return Group(*lines)


def _denial_text(d: AccessDecision) -> str:
    verb = " e ".join(w for w, bit in (("leitura", 4), ("escrita", 2), ("execução/acesso", 1)) if d.want & bit)
    return f"O usuário '{d.user.name}' não possui permissão de {verb} no objeto '{d.path}'."


def render_acl_trace(decisions: list[AccessDecision]) -> Group:
    """Uma linha por verificação feita durante o comando (sec_trace on)."""
    lines = []
    for d in decisions:
        t = Text("[ACL] ", style="bold magenta")
        t.append(f"{d.action:<16} {d.path:<28} {mode_string(d.mode, d.is_dir)} {d.owner}:{d.group}  "
                 f"usuário {d.user.name} → classe {d.applied} ({d.class_bits}) → ")
        t.append("PERMITIDO" if d.allowed else "NEGADO", style="bold green" if d.allowed else "bold red")
        lines.append(t)
    return Group(*lines)


def render_privilege_denied(message: str) -> Group:
    t = Text("[NEGADO] ", style="bold red")
    t.append(message)
    return Group(t, Text("Tentativa não autorizada registrada nos logs do sistema.", style="yellow"))


def render_identity(cred: Credentials, groups: list[str]) -> Text:
    t = Text()
    t.append(f"uid={cred.uid}({cred.name}) gid={cred.gid}({cred.group_name}) grupos={','.join(groups)} | modo: ")
    t.append(cred.mode, style="bold red" if cred.is_root else "bold green")
    if cred.via:
        t.append(f" (elevado via sudo por {cred.via})", style="dim")
    return t


def render_scan(report: ScanReport, verbose: bool = False) -> Group:
    """Relatório no formato do Exemplo 3.2."""
    parts = [
        Text("[MÓDULO DE SEGURANÇA - VARREDURA DE INTEGRIDADE]", style="bold"),
        Text(f"Analisando {report.files} arquivos em {report.start} em busca de "
             f"{report.signatures_loaded} assinaturas maliciosas e hashes corrompidos..."),
    ]
    width = max((len(r.path) for r in report.results), default=10) + 2
    for r in report.results:
        if r.clean and not r.healed_blocks and not verbose and r.kind != "arquivo":
            continue
        line = Text(f"- {r.path:<{width}}: ")
        details = []
        if r.bad_blocks:
            line.append("[ALERTA] Hash do bloco difere do registro oficial!", style="bold red")
            details.append(f"  Blocos afetados: {r.bad_blocks}")
            details.append("  Resultado: Possível modificação direta não autorizada no bloco do disco.")
            if r.repair_failed:
                details.append("  Correção: impossível — não há cópia íntegra (sem redundância, ou ela foi "
                               "sobrescrita junto). Restaure de um backup.")
        elif r.signatures:
            line.append(f"[ALERTA] Assinatura maliciosa: {', '.join(r.signatures)}", style="bold red")
        elif r.healed_blocks:
            line.append(f"[CORRIGIDO] blocos {r.healed_blocks} restaurados da redundância do RAID",
                        style="bold yellow")
            details.append("  Resultado: o conteúdo adulterado foi substituído pela cópia íntegra (espelho/paridade).")
        elif r.encrypted:
            line.append("[OK - Criptografado e Íntegro]", style="green")
        else:
            line.append("[OK - Íntegro]" if r.kind != "arquivo" else "[OK]", style="green")
        if r.quarantined:
            details.append(f"  Ação: movido para {r.quarantined} (permissões 000)")
        elif r.quarantine_error:
            details.append(f"  Ação: quarentena impossível — {r.quarantine_error}")
        elif r.signatures and r.path.startswith(QUARANTINE_DIR + "/"):
            details.append("  (já está em quarentena)")
        parts.append(line)
        parts.extend(Text(d, style="yellow") for d in details)
    alerts = sum(1 for r in report.results if not r.clean)
    healed = sum(len(r.healed_blocks) for r in report.results)
    summary = Text(f"Resumo: {report.blocks_checked} blocos verificados | ")
    summary.append(f"{alerts} alerta(s)", style="bold red" if alerts else "bold green")
    if healed:
        summary.append(f" | {healed} bloco(s) corrigido(s)", style="bold yellow")
    parts.append(summary)
    return Group(*parts)


def render_matrix(objects: list[tuple[str, str]], users: list[str], rights: dict[tuple[str, str], str]) -> Table:
    """Matriz de acesso: linhas = usuários, colunas = objetos, células = direitos efetivos."""
    table = Table(title="[MATRIZ DE ACESSO] direitos efetivos", title_style="bold", title_justify="left",
                  caption="considera as permissões do objeto e o x de cada diretório do caminho",
                  caption_justify="left", box=box.SIMPLE_HEAD)
    table.add_column("usuário", style="bold")
    for path, perms in objects:
        table.add_column(Text(f"{path}\n{perms}", justify="center"), justify="center")
    for user in users:
        row = []
        for path, _ in objects:
            cell = Text()
            for c in rights[(user, path)]:
                cell.append(c, style=RIGHT_STYLE[c])
            row.append(cell)
        table.add_row(user, *row)
    return table


def render_dump(block: int, data: bytes, owner: str, where: str, expected_ok: bool | None) -> Group:
    parts = [Text(f"[DUMP] bloco lógico {block} — {owner} — {where}", style="bold")]
    if expected_ok is not None:
        parts.append(Text("hash confere com o registro oficial" if expected_ok
                          else "HASH DIFERE DO REGISTRO OFICIAL", style="green" if expected_ok else "bold red"))
    shown = data.rstrip(b"\0")
    limit = 256
    for off in range(0, min(len(shown), limit), 16):
        chunk = data[off:off + 16]
        hexs = " ".join(f"{b:02x}" for b in chunk)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        parts.append(Text(f"{off:04x}  {hexs:<48}  {text}", style="grey70"))
    rest = len(data.rstrip(b"\0"))
    if rest > limit:
        parts.append(Text(f"... (+{rest - limit} bytes não nulos)", style="dim"))
    if not shown:
        parts.append(Text("(bloco zerado)", style="dim"))
    return Group(*parts)
