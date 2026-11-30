"""Exibição da gerência de memória (formatos dos Exemplos 4.1 e 4.2 do enunciado)."""

from rich import box
from rich.console import Group
from rich.table import Table
from rich.text import Text

from ..fs.units import compress_runs, fmt_size, plural
from ..proc.process import KERNEL
from .contiguous import FITS, Hole
from .manager import MEMORY_ACCESS_NS, R_RESET_MS, AccessResult, MemoryManager
from .replacement import SimResult

KB, MB = 1024, 1024 * 1024
PALETTE = ["cyan", "green", "magenta", "yellow", "blue", "bright_cyan", "bright_green", "bright_magenta",
           "bright_yellow", "bright_blue", "dark_orange", "orchid"]
STEP_STYLE = {"info": "", "hit": "green", "miss": "bold yellow", "fault": "bold red", "policy": "cyan",
              "evict": "yellow", "load": "green", "update": "bold green"}
BAR_WIDTH = 64


def color_of(pid: int, kind: str = "") -> str:
    if kind == KERNEL or pid == 0:
        return "bold red"
    return PALETTE[pid % len(PALETTE)]


def fmt_mb(n: int) -> str:
    s = f"{n / MB:.2f}".rstrip("0")
    return f"{s}0 MB" if s.endswith(".") else f"{s} MB"


def fmt_kb(n: int) -> str:
    return f"{n // KB} KB" if n % KB == 0 else fmt_size(n)


def _pages_text(pages: list[int]) -> str:
    if len(pages) == 1:
        return f"Página {pages[0]}"
    if len(pages) <= 4:
        return "Páginas " + ", ".join(map(str, pages[:-1])) + f" e {pages[-1]}"
    return f"Páginas {pages[0]} a {pages[-1]}"


def _num(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


# ===================================================================== criação / encerramento
def render_critical_created(proc, fit: str) -> Group:
    r = proc.region
    return Group(
        Text(f"[CRIAÇÃO DE PROCESSO CRÍTICO - ÁREA RESERVADA] {proc.label} | estratégia {FITS[fit]}", style="dim"),
        Text(f"- Alocado de forma contígua na Área Reservada: [{fmt_mb(r.start)} até {fmt_mb(r.end)}] "
             f"({fmt_kb(r.size)})", style="bold green"),
        Text(f"  registros da MMU: base 0x{r.start:06X} | limite {fmt_kb(r.size)} (0x{r.size:X}) — "
             "sem paginação", style="dim"),
    )


def render_paged_created(proc, mm: MemoryManager) -> Group:
    sp, ps = proc.space, mm.page_size
    lines = [Text(f"[CRIAÇÃO DE PROCESSO NÃO CRÍTICO - MEMÓRIA VIRTUAL] {proc.label}", style="bold")]
    text_bytes = sum(e.file_bytes for e in sp.pages[:sp.text_pages])
    data_bytes = proc.size - text_bytes
    lines.append(Text(f"Tamanho do Processo : {fmt_kb(proc.size)} ({proc.size} Bytes)"))
    lines.append(Text(f"Tamanho da Página   : {fmt_kb(ps)} ({ps} Bytes)"))
    if sp.text_pages:
        lines.append(Text(f"Código (executável) : {sp.program_path} — {text_bytes} B / {fmt_kb(ps)} = "
                          f"{_num(text_bytes / ps)} -> {plural(sp.text_pages, 'página')} r-x (Páginas 0"
                          f"{'' if sp.text_pages == 1 else f' a {sp.text_pages - 1}'}), lidas sob demanda do disco"))
    data_pages = [e.page for e in sp.pages[sp.text_pages:]]
    if data_pages:
        prefix = "Dados               : " if sp.text_pages else "Cálculo de Páginas  : "
        lines.append(Text(f"{prefix}{fmt_kb(data_bytes)} / {fmt_kb(ps)} = {_num(data_bytes / ps)} -> Requer "
                          f"{plural(len(data_pages), 'Página Lógica', 'Páginas Lógicas')} ({_pages_text(data_pages)})."))
    lines.append(Text(""))
    lines.append(Text("--- ANÁLISE DE FRAGMENTAÇÃO INTERNA ---", style="bold"))
    pages = sp.pages
    i = 0
    while i < len(pages):
        j = i
        if pages[i].used == ps:
            while j + 1 < len(pages) and pages[j + 1].used == ps and pages[j + 1].backing == pages[i].backing:
                j += 1
        code = " [código r-x]" if pages[i].backing == "arquivo" else ""
        if j - i >= 2:
            lines.append(Text(f"Páginas Lógicas {i} a {j} : {ps} Bytes ocupados (100%) cada{code}"))
        else:
            for k in range(i, j + 1):
                ek = pages[k]
                code = " [código r-x]" if ek.backing == "arquivo" else ""
                lines.append(Text(f"Página Lógica {k} : {ek.used} Bytes ocupados "
                                  f"({_num(100 * ek.used / ps)}%{' de uso' if ek.used < ps else ''}){code}",
                                  style="" if ek.used == ps else "yellow"))
        i = j + 1
    waste = [e for e in pages if e.used < ps]
    total = sum(ps - e.used for e in waste)
    if waste:
        where = (f"na Página Lógica {waste[0].page}" if len(waste) == 1
                 else "nas Páginas Lógicas " + " e ".join(str(e.page) for e in waste))
        lines.append(Text(f"Fragmentação Interna Total: {total} Bytes de desperdício {where}.", style="bold yellow"))
    else:
        lines.append(Text("Fragmentação Interna Total: 0 Bytes (o tamanho é múltiplo da página).", style="bold green"))
    lines.append(Text("Status: Tabela de Páginas gerada sem alocar molduras na RAM (Alocação por demanda).",
                      style="bold green"))
    return Group(*lines)


def render_terminated(proc, freed: dict) -> Group:
    if "region" in freed:
        r = freed["region"]
        return Group(
            Text(f"[ENCERRAMENTO DE PROCESSO CRÍTICO] Processo '{proc.name}' finalizado.", style="bold"),
            Text(f"Área de {fmt_kb(r.size)} no intervalo [{fmt_mb(r.start)} a {fmt_mb(r.end)}] liberada na "
                 "Área Reservada da RAM.", style="green"))
    return Group(
        Text(f"[ENCERRAMENTO DE PROCESSO] Processo '{proc.name}' (PID {proc.pid}) finalizado.", style="bold"),
        Text(f"{plural(freed['frames'], 'moldura liberada', 'molduras liberadas')} na RAM dinâmica (zeradas) | "
             f"{plural(freed['slots'], 'página liberada', 'páginas liberadas')} no swap.", style="green"))


# ===================================================================== área reservada
def _reserved_lines(mm: MemoryManager) -> list[Text]:
    items = mm.reserved.layout()
    holes = [x for x in items if isinstance(x, Hole)]
    fragmented = len(holes) > 1
    names = [x.name for x in items if not isinstance(x, Hole)]
    width = max([len(n) for n in names] + [20])
    rng_width = max(len(f"[{fmt_mb(x.start)} - {fmt_mb(x.end)}]") for x in items)
    lines, hole_no = [], 0
    for x in items:
        rng = f"{f'[{fmt_mb(x.start)} - {fmt_mb(x.end)}]':<{rng_width}}"
        size = f"({fmt_kb(x.size)})"
        if isinstance(x, Hole):
            hole_no += 1
            label = f"FRAGMENTO LIVRE {hole_no}" if fragmented else "Bloco Livre Contíguo"
            status = "[LIVRE - LACUNA]" if fragmented else "[LIVRE]"
            t = Text(f"{rng} : {label:<{width}} {size:<10} ", style="grey62")
            t.append(status, style="bold yellow" if fragmented else "green")
        else:
            proc = mm.procs.procs.get(x.pid)
            t = Text(f"{rng} : ")
            t.append(f"{x.name:<{width}}", style=color_of(x.pid, proc.kind if proc else ""))
            t.append(f" {size:<10} ")
            t.append("[OCUPADO]", style="bold")
        lines.append(t)
    return lines


def _reserved_bar(mm: MemoryManager) -> Group:
    unit = mm.reserved_size / BAR_WIDTH
    bar = Text("  ")
    for i in range(BAR_WIDTH):
        addr = int(i * unit + unit / 2)
        owner = next((r for r in mm.reserved.regions if r.start <= addr < r.end), None)
        if owner is None:
            bar.append("·", style="grey35")
        else:
            proc = mm.procs.procs.get(owner.pid)
            bar.append("█", style=color_of(owner.pid, proc.kind if proc else ""))
    return Group(bar, Text(f"  (mapa proporcional: cada caractere ≈ {fmt_kb(int(unit))}; · = livre)", style="grey42"))


def render_reserved(mm: MemoryManager, title: str | None = None, diagnosis: bool = True) -> Group:
    title = title or (f"--- MAPA DA ÁREA CRÍTICA/RESERVADA DA RAM (Total: {fmt_mb(mm.reserved_size).replace('.0 MB', ' MB')}"
                      " - Alocação Fixa) ---")
    parts = [Text(title, style="bold"), *_reserved_lines(mm), _reserved_bar(mm)]
    if diagnosis:
        parts += [Text(""), render_external_diagnosis(mm)]
    return Group(*parts)


def render_external_diagnosis(mm: MemoryManager) -> Group:
    f = mm.reserved.fragmentation()
    lines = [
        Text("--- DIAGNÓSTICO DE FRAGMENTAÇÃO EXTERNA ---", style="bold"),
        Text(f"{'Ocupação da Área Reservada':<41}: {fmt_kb(f.used)} de {fmt_kb(f.total)} "
             f"({100 * f.used / f.total:.0f}%, {FITS[mm.fit]})"),
        Text(f"Total de Memória Livre na Área Reservada : {fmt_kb(f.free)} ({fmt_mb(f.free)})"),
        Text(f"Maior Bloco Contíguo Disponível          : {fmt_kb(f.largest)} ({fmt_mb(f.largest)})"),
    ]
    if f.fragmented:
        t = Text("Fragmentação Externa Detectada           : ")
        t.append(f"SIM ({f.holes} fragmentos não contíguos)", style="bold red")
        lines.append(t)
        lines.append(Text(f"Índice de Fragmentação Externa           : {f.percent:.0f}% (1 − maior bloco / livre)",
                          style="dim"))
        lines.append(Text(f"Status: Uma requisição contígua de {fmt_kb(f.failing_request)} falhará por ausência "
                          "de bloco único.", style="bold yellow"))
        lines.append(Text("Sugestão: 'memory_compact --reserved' reúne as lacunas em um único bloco.", style="dim"))
    else:
        t = Text("Fragmentação Externa Detectada           : ")
        t.append("NÃO" + (" (todo o espaço livre está em um único bloco)" if f.free else " (área cheia)"),
                 style="bold green")
        lines.append(t)
        if f.free:
            lines.append(Text(f"Status: qualquer requisição contígua de até {fmt_kb(f.largest)} será atendida.",
                              style="green"))
    return Group(*lines)


def render_compaction(relocs, mm: MemoryManager) -> Group:
    parts = [Text("[EXECUTANDO COMPACTAÇÃO DA ÁREA RESERVADA DA RAM]", style="bold"),
             Text("Realocando blocos contíguos para eliminar a fragmentação externa...")]
    if not relocs:
        parts.append(Text("- Nada a realocar: os blocos já estão contíguos no início da área.", style="green"))
    for m in relocs:
        r = m.region
        parts.append(Text(f"- Mapeamento de '{r.name}': [{fmt_mb(m.old)} a {fmt_mb(m.old + r.size)}] -> Ajustado "
                          f"para: [{fmt_mb(m.new)} a {fmt_mb(m.new + r.size)}]", style="bold cyan"))
        ok = "SHA-256 do conteúdo preservado" if m.preserved else "CONTEÚDO DIVERGENTE"
        parts.append(Text(f"  {fmt_kb(r.size)} copiados na RAM | registro base 0x{m.old:06X} → 0x{m.new:06X} | {ok}",
                          style="dim" if m.preserved else "bold red"))
    parts.append(Text(""))
    parts.append(render_reserved(mm, "--- MAPA APÓS COMPACTAÇÃO ---", diagnosis=False))
    f = mm.reserved.fragmentation()
    if not f.fragmented:
        parts.append(Text(f"Resultado: Fragmentação externa eliminada. Maior bloco contíguo: {fmt_kb(f.largest)}.",
                          style="bold green"))
    return Group(*parts)


# ===================================================================== memória virtual
def _frame_grid(mm: MemoryManager, per_row: int = 8) -> list[Text]:
    """Uma célula por moldura: PID:página (* = modificada) ou · (livre)."""
    lines = []
    width = len(str(mm.n_frames - 1))
    for start in range(0, mm.n_frames, per_row):
        t = Text(f"  [{start:>{width}}] ", style="grey50")
        for f in range(start, min(start + per_row, mm.n_frames)):
            s = mm.frames[f]
            if s is None:
                t.append(f"{'·':<9}", style="grey35")
                continue
            cell = f"{s.proc.pid}:{s.entry.page}"
            t.append(cell, style=f"bold {color_of(s.proc.pid)}")
            t.append("*" if s.entry.dirty else " ", style="yellow")
            t.append(" " * max(1, 8 - len(cell)))
        lines.append(t)
    return lines


def render_virtual(mm: MemoryManager) -> Group:
    ps = mm.page_size
    used = mm.n_frames - mm.free_frames
    parts = [Text(f"--- MEMÓRIA VIRTUAL (RAM dinâmica: {fmt_kb(mm.virtual_size)} = {mm.n_frames} molduras de "
                  f"{fmt_kb(ps)} | endereço físico 0x{mm.dynamic_base:06X}+ | substituição: {mm.policy.label}) ---",
                  style="bold"),
             *_frame_grid(mm),
             Text("  [n] = 1ª moldura da linha | célula = PID:página (* = modificada, M=1) | · = livre",
                  style="grey42")]
    t = Text("Ocupação da RAM dinâmica: ")
    t.append(f"{used}/{mm.n_frames} molduras ({100 * used / mm.n_frames:.1f}%)",
             style="bold red" if not mm.free_frames else "bold")
    t.append(f" | livres: {mm.free_frames}")
    parts.append(t)

    procs = mm.paged_processes()
    if procs:
        table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
        for col in ("PID", "processo", "tamanho", "páginas", "RAM", "swap", "faltas", "frag.int"):
            table.add_column(col, justify="left" if col == "processo" else "right", no_wrap=True)
        for p in procs:
            sp = p.space
            table.add_row(str(p.pid), Text(p.name, style=color_of(p.pid)), fmt_kb(p.size),
                          str(len(sp.pages)), str(len(sp.resident())), str(len(sp.swapped())),
                          str(sp.stats["faults"]), f"{sp.internal_fragmentation} B")
        parts.append(table)
        total_v = sum(p.space.virtual_size for p in procs)
        capacity = mm.virtual_size + (mm.swap.slots * ps if mm.swap else 0)
        parts.append(Text(f"Espaço virtual dos processos: {fmt_kb(total_v)} | RAM dinâmica + swap: {fmt_kb(capacity)}"
                          + (f" | o espaço virtual é {total_v / mm.virtual_size:.1f}× a RAM dinâmica"
                             if total_v > mm.virtual_size else ""), style="dim"))
    else:
        parts.append(Text("Nenhum processo comum em execução.", style="dim"))
    parts.append(render_swap_line(mm))
    parts.append(render_stats(mm))
    parts.append(Text(""))
    parts.append(render_internal_fragmentation(mm))
    return Group(*parts)


def render_swap_line(mm: MemoryManager) -> Text:
    sw = mm.swap
    if sw is None:
        return Text("Swap: inativo — sem swap, páginas modificadas não podem sair da RAM (use 'swapon --size 64KB')",
                    style="yellow")
    t = Text("Swap: ")
    t.append(f"{sw.path}", style="bold")
    t.append(f" — {sw.used}/{sw.slots} páginas em uso ({100 * sw.used / sw.slots:.0f}%) | cifrado (chave efêmera) | "
             f"gravações {sw.stats['writes']}, leituras {sw.stats['reads']}")
    return t


def render_stats(mm: MemoryManager) -> Group:
    s = mm.stats
    p, eat, service = mm.effective_access_time()
    line = Text(f"Referências: {s['refs']} | acertos: {s['hits']} | page faults: {s['faults']} ({100 * p:.1f}%) | "
                f"zero-fill: {s['zero_fill']} | do executável: {s['file_loads']} | swap-in: {s['swap_in']} | "
                f"swap-out: {s['swap_out']} | descartes (limpas): {s['discards']}")
    svc = f"{service / 1e6:g} ms" if service >= 1e6 else f"{service / 1e3:g} µs"
    eat_text = (f"{eat / 1e6:.2f} ms" if eat >= 1e6 else f"{eat / 1000:.1f} µs" if eat >= 1000 else f"{eat:.0f} ns")
    return Group(line, Text(f"Tempo efetivo de acesso (EAT) = (1 − p) × {MEMORY_ACCESS_NS} ns + p × {svc} "
                            f"({mm.disk_type.upper()}) = {eat_text}", style="dim"))


def render_internal_fragmentation(mm: MemoryManager) -> Group:
    ps = mm.page_size
    items = mm.internal_fragmentation()
    lines = [Text("--- ANÁLISE DE FRAGMENTAÇÃO INTERNA (páginas subutilizadas) ---", style="bold")]
    if not items:
        lines.append(Text("Nenhuma página subutilizada.", style="green"))
        return Group(*lines)
    for proc, e in items:
        where = f"Moldura {e.frame}" if e.present else ("swap" if e.swap_slot is not None else "não carregada")
        lines.append(Text(f"{proc.name} (PID {proc.pid}) Página Lógica {e.page}: {e.used} de {ps} Bytes usados "
                          f"({100 * e.used / ps:.0f}%) → {ps - e.used} Bytes desperdiçados [{where}]", style="yellow"))
    virtual, resident = mm.internal_waste()
    lines.append(Text(f"Fragmentação Interna Total: {virtual} Bytes no espaço virtual | {resident} Bytes ocupando "
                      "molduras da RAM agora", style="bold yellow"))
    return Group(*lines)


def render_swap(mm: MemoryManager) -> Group:
    sw = mm.swap
    parts = [render_swap_line(mm)]
    if sw is None:
        return Group(*parts)
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False, title=f"Slots de {sw.path} (slot 0 = cabeçalho)",
                  title_justify="left", title_style="bold")
    for col in ("slot", "processo", "página", "bloco(s) do volume", "situação"):
        table.add_column(col, no_wrap=True)
    free = []
    for slot in range(1, sw.total_slots):
        owner = sw.holder(slot)
        if owner is None:
            free.append(slot)
            continue
        pid, page = owner
        proc = mm.procs.procs.get(pid)
        e = proc.space.pages[page] if proc else None
        state = "só no swap" if e and not e.present else ("também na RAM (cópia limpa)" if e else "?")
        table.add_row(str(slot), Text(proc.name if proc else str(pid), style=color_of(pid)), str(page),
                      ", ".join(map(str, sw.blocks(slot))), state)
    if sw.used:
        parts.append(table)
    parts.append(Text(f"Slots livres: {compress_runs(free) if free else 'nenhum'}", style="dim"))
    return Group(*parts)


def render_mem_report(mm: MemoryManager) -> Text:
    """Relatório periódico (uma linha) de ocupação e fragmentação."""
    f = mm.reserved.fragmentation()
    virtual, _ = mm.internal_waste()
    used = mm.n_frames - mm.free_frames
    p, _, _ = mm.effective_access_time()
    t = Text(f"[RELATÓRIO DE MEMÓRIA t={mm.clock.now} ms] ", style="bold magenta")
    t.append(f"Reservada: {fmt_kb(f.used)}/{fmt_kb(f.total)}, frag. externa "
             f"{'SIM (' + str(f.holes) + ' lacunas)' if f.fragmented else 'não'} | Virtual: {used}/{mm.n_frames} "
             f"molduras, frag. interna {virtual} B | ")
    t.append(f"Swap: {mm.swap.used}/{mm.swap.slots}" if mm.swap else "Swap: inativo")
    t.append(f" | faltas {mm.stats['faults']}/{mm.stats['refs']} ({100 * p:.0f}%)")
    return t


# ===================================================================== processos e tabelas
def render_ps(kernel) -> Group:
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False, title=f"[PROCESSOS] relógio: {kernel.clock.now} ms",
                  title_justify="left", title_style="bold")
    for col in ("PID", "nome", "dono", "estado", "memória", "faltas"):
        table.add_column(col, justify="right" if col in ("PID", "faltas") else "left", no_wrap=True)
    for p in kernel.procs:
        if p.region is not None:
            kind = "núcleo" if p.kind == KERNEL else "crítico"
            where = Text(f"{kind}: {fmt_mb(p.region.start)[:-3]}–{fmt_mb(p.region.end)}", style="red")
        elif p.space is not None:
            sp = p.space
            where = Text(f"{len(sp.pages)} pág, {len(sp.resident())} RAM, {len(sp.swapped())} swap")
        else:
            where = Text("liberada (terminou)", style="grey50")
        state = Text(p.state.upper() if p.state not in ("pronto", "residente") else p.state,
                     style={"EXECUTANDO": "bold yellow", "BLOQUEADO": "bold red", "PRONTO": "green",
                            "CONCLUÍDO": "grey62", "ENCERRADO": "red", "NOVO": "cyan"}.get(p.state, ""))
        table.add_row(str(p.pid), Text(p.name, style=color_of(p.pid, p.kind)), p.user, state, where,
                      f"{p.stats['faults']}/{p.stats['refs']}")
    return Group(table, Text("memória: crítico/núcleo = região contígua da área reservada | pág = páginas "
                             "(paginada) | faltas = page faults / referências", style="grey42"))


def render_page_table(proc, mm: MemoryManager) -> Group:
    sp, ps = proc.space, mm.page_size
    title = (f"Tabela de páginas de {proc.label} — {plural(len(sp.pages), 'página')} de {fmt_kb(ps)}"
             + (f" | código de {sp.program_path}" if sp.program_path else ""))
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False, collapse_padding=True, title=title, title_justify="left",
                  title_style="bold")
    for col in ("pág", "moldura", "físico", "VRM", "prot", "origem", "swap", "carga", "últ.uso", "uso"):
        table.add_column(col, justify="right" if col in ("pág", "moldura", "carga", "últ.uso", "uso") else "left",
                         no_wrap=True)
    for e in sp.pages:
        bits = Text()
        for flag, on in (("V", e.present), ("R", e.referenced), ("M", e.dirty)):
            bits.append(flag if on else "-", style="bold green" if on else "grey42")
        table.add_row(
            str(e.page), str(e.frame) if e.present else "—",
            f"0x{mm.frame_addr(e.frame):06X}" if e.present else "—", bits, e.prot,
            "exec." if e.backing == "arquivo" else "anôn.",
            str(e.swap_slot) if e.swap_slot is not None else "—",
            f"t={e.loaded_at}" if e.present and e.loaded_at is not None else "—",
            f"t={e.last_access}" if e.last_access is not None else "—",
            Text(f"{100 * e.used / ps:.0f}%", style="" if e.used == ps else "yellow"))
    return Group(table, Text(f"V = presente na RAM | R = referenciada (zerado pelo relógio a cada {R_RESET_MS} ms) | "
                             "M = modificada (vai para o swap ao sair) | origem: exec. = código do executável, "
                             "anôn. = dados (zero-fill/swap)", style="grey42"))


# ===================================================================== acessos
def _access_value(r: AccessResult) -> str:
    data = r.data or b""
    shown = data.rstrip(b"\0")
    if not shown:
        return f"{len(data)} bytes zerados"
    text = shown.decode(errors="replace")
    printable = "".join(c if c.isprintable() else "." for c in text)
    return f"'{printable[:40]}'" + ("…" if len(printable) > 40 else "")


def render_steps(r: AccessResult) -> list[Text]:
    lines = []
    for s in r.steps:
        if s.kind == "fault":
            lines.append(Text(""))
        t = Text(s.text, style=STEP_STYLE.get(s.kind, ""))
        lines.append(t)
    return lines


def render_access(r: AccessResult, mm: MemoryManager, instruction: str) -> Group:
    proc = r.proc
    parts = [Text("[CPU - REFERÊNCIA DE MEMÓRIA EM EXECUÇÃO]", style="bold")]
    if r.violation:
        parts.append(Text(f"{proc.name} executa {instruction}...", style=""))
        parts.append(Text(f"[TRAP] {r.violation[0].upper()}{r.violation[1:]}.", style="bold red"))
        parts.append(Text(f"Processo {proc.label} encerrado pelo kernel (SIGSEGV); memória liberada e evento "
                          "registrado no log de segurança.", style="red"))
        return Group(*parts)
    parts += render_steps(r)
    verb = {"r": "lido", "x": "buscado (instrução)", "w": "gravado"}[r.op]
    where = (f"endereço lógico 0x{r.vaddr:X} (página {r.page} + {r.offset}) → físico 0x{r.paddr:06X}"
             if r.page is not None else f"endereço lógico 0x{r.vaddr:X} → físico 0x{r.paddr:06X}")
    extra = " | bit M=1 (página modificada)" if r.op == "w" and r.page is not None else ""
    parts.append(Text(""))
    parts.append(Text(f"Instrução {instruction} concluída em t={mm.clock.now} ms: {where} | {verb}: "
                      f"{_access_value(r)}{extra}", style="bold"))
    return Group(*parts)


def render_translation(r: AccessResult, mm: MemoryManager) -> Group:
    if r.page is None:  # processo crítico (contíguo)
        return Group(Text("[TRADUÇÃO DE ENDEREÇO: BASE + DESLOCAMENTO (ÁREA RESERVADA)]", style="bold"),
                     *render_steps(r))
    parts = [Text("[TRADUÇÃO DE ENDEREÇO: PÁGINA LÓGICA -> MOLDURA FÍSICA]", style="bold")]
    if r.fault:
        parts += render_steps(r)
        parts.append(Text(""))
    status = Text("[HIT]", style="bold green") if r.hit else Text("[PAGE FAULT → página carregada]", style="bold yellow")
    line = Text(f"Solicitação: Página Lógica {r.page} -> Mapeada na Moldura Física {r.frame} (RAM Dinâmica) ")
    line.append_text(status)
    parts.append(line)
    ps = mm.page_size
    parts.append(Text(f"Endereço lógico 0x{r.vaddr:X} = página {r.page} × {ps} + deslocamento {r.offset} → "
                      f"físico = 0x{mm.dynamic_base:06X} (início da RAM dinâmica) + {r.frame} × {ps} + {r.offset} = "
                      f"0x{r.paddr:06X}", style="dim"))
    return Group(*parts)


def render_refs(proc, results: list[AccessResult], mm: MemoryManager, op: str) -> Group:
    title = Text(f"[REFERÊNCIAS DE MEMÓRIA] {proc.label}: {len(results)} acessos de "
                 f"{'escrita' if op == 'w' else 'leitura'} | substituição: {mm.policy.label}", style="bold")
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    for col in ("t", "página", "resultado", "moldura", "origem", "vítima"):
        table.add_column(col, justify="right" if col in ("t", "página", "moldura") else "left")
    faults = 0
    for r in results:
        if r.violation:
            table.add_row("", str(r.page), Text("SIGSEGV", style="bold red"), "", "", r.violation)
            break
        faults += r.fault
        res = Text("HIT", style="green") if r.hit else Text("FALTA", style="bold red")
        victim = ""
        if r.victim:
            vp, vpage, vframe, action = r.victim
            victim = f"PID {vp.pid} pág. {vpage} ({action})"
        table.add_row(str(r.t), str(r.page), res, str(r.frame), r.source or "RAM", victim)
    n = len([r for r in results if not r.violation])
    return Group(title, table, Text(f"Faltas de página: {faults}/{n} ({100 * faults / n if n else 0:.0f}%) | "
                             f"molduras livres: {mm.free_frames}/{mm.n_frames}", style="bold"))


# ===================================================================== simulador
def render_simulation(r: SimResult) -> Group:
    width = max(2, max(len(str(x)) for x in r.refs) + 1)
    head = Text(f"[{r.label}] {r.frames} molduras | {r.total_faults} faltas em {len(r.refs)} referências "
                f"({r.fault_rate:.0f}%)", style="bold")
    refs = Text(f"{'referência':<11}: ", style="bold")
    for x in r.refs:
        refs.append(f"{x:>{width}}")
    rows = []
    for f in range(r.frames):
        t = Text(f"{'moldura ' + str(f):<11}: ", style="grey62")
        prev = None
        for i, snap in enumerate(r.snapshots):
            v = snap[f]
            changed = r.faults[i] and v is not None and (prev is None or prev != v)
            cell = f"{v:>{width}}" if v is not None else " " * width
            t.append(cell, style="bold yellow" if changed else ("" if v is not None else "grey42"))
            prev = v
        rows.append(t)
    marks = Text(f"{'falta':<11}: ", style="bold")
    for fault in r.faults:
        marks.append(f"{'F' if fault else '·':>{width}}", style="bold red" if fault else "grey42")
    return Group(head, refs, *rows, marks)


def render_sim_compare(results: list[SimResult]) -> Table:
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False, title="Comparação", title_justify="left", title_style="bold")
    for col in ("algoritmo", "molduras", "faltas", "taxa de faltas", "acertos"):
        table.add_column(col, justify="left" if col == "algoritmo" else "right")
    best = min(r.total_faults for r in results)
    for r in results:
        style = "bold green" if r.total_faults == best else ""
        table.add_row(Text(r.label, style=style), str(r.frames), Text(str(r.total_faults), style=style),
                      f"{r.fault_rate:.0f}%", str(len(r.refs) - r.total_faults))
    return table


def render_boot(kernel) -> list[Text]:
    cfg, mm = kernel.config, kernel.memory
    total = cfg.ram_reserved + cfg.ram_virtual
    lines = [Text(f"RAM: {fmt_size(total) if total % MB == 0 else fmt_kb(total)} = área reservada {fmt_size(cfg.ram_reserved)} "
                  f"(núcleo {fmt_size(cfg.ram_kernel)}) + memória virtual {fmt_size(cfg.ram_virtual)} "
                  f"({cfg.frames} molduras de {fmt_size(cfg.page_size)}) | substituição {mm.policy.label} | "
                  f"área reservada {FITS[mm.fit]}", style="dim")]
    lines += [Text(m, style="dim") for m in kernel.boot_log]
    return lines
