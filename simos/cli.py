"""Utilitários de linha de comando compartilhados pelos comandos do shell."""

import shlex
import sys


class UsageError(Exception):
    pass


def parse_args(arg: str, flags=(), options=(), aliases=None):
    """Separa flags (-p), opções com valor (--size 10KB / --size=10KB) e argumentos posicionais."""
    aliases = aliases or {}
    try:
        tokens = shlex.split(arg)
    except ValueError:
        raise UsageError("aspas não fechadas") from None
    found, opts, pos = set(), {}, []
    i, only_positional = 0, False
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if only_positional or tok == "-" or not tok.startswith("-") or tok[1:].isdigit():
            pos.append(tok)
            continue
        if tok == "--":
            only_positional = True
            continue
        name, eq, value = tok.partition("=")
        name = aliases.get(name, name)
        if name in flags and not eq:
            found.add(name)
        elif name in options:
            if not eq:
                if i >= len(tokens):
                    raise UsageError(f"a opção {name} exige um valor")
                value = tokens[i]
                i += 1
            opts[name] = value
        else:
            raise UsageError(f"opção desconhecida: {tok}")
    return found, opts, pos


def parse_int(text: str, what: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise UsageError(f"{what} deve ser um número inteiro") from None


def generate_content(name: str, size: int) -> bytes:
    """Conteúdo de teste legível e determinístico com exatamente `size` bytes."""
    chunks, total, i = [], 0, 1
    label = name.encode()
    while total < size:
        line = label + f" :: linha {i:05d} :: conteudo simulado\n".encode()
        chunks.append(line)
        total += len(line)
        i += 1
    return b"".join(chunks)[:size]


def read_secret(prompt: str) -> str:
    """Lê uma senha mostrando '*' a cada caractere (terminal) ou uma linha da entrada (pipe)."""
    if not sys.stdin.isatty():
        sys.stdout.write(prompt)
        sys.stdout.flush()
        line = sys.stdin.readline()
        sys.stdout.write("*" * len(line.rstrip("\n")) + "\n")
        return line.rstrip("\n")
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    sys.stdout.write(prompt)
    sys.stdout.flush()
    chars: list[str] = []
    try:
        tty.setraw(fd)
        while True:
            ch = sys.stdin.read(1)
            if ch in ("\r", "\n"):
                break
            if ch == "\x03":
                raise KeyboardInterrupt
            if ch in ("\x7f", "\b"):
                if chars:
                    chars.pop()
                    sys.stdout.write("\b \b")
            elif ch.isprintable():
                chars.append(ch)
                sys.stdout.write("*")
            sys.stdout.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write("\r\n")
        sys.stdout.flush()
    return "".join(chars)
