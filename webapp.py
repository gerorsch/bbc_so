"""Ponte entre o SimOS e o terminal do navegador (Pyodide + xterm.js).

O mesmo Shell do terminal roda em WebAssembly; só muda a "borda":
  - a saída do rich é capturada (ANSI) e devolvida ao xterm.js a cada comando;
  - perguntas interativas (senha, confirmação) não podem bloquear o navegador.
    O comando é interrompido com NeedInput, o terminal coleta a resposta e o
    comando é reexecutado do início com as respostas já dadas. Nada é alterado
    na máquina antes dessas perguntas, então a reexecução é segura; a saída já
    exibida na tentativa anterior é descartada para não aparecer duplicada.
  - a imagem da máquina fica em /persist, montado pelo JavaScript sobre o
    IndexedDB: discos, usuários e arquivos sobrevivem ao recarregar a página.
"""

import io
import json
import os
import traceback

from rich.console import Console
from rich.text import Text

from main import build_parser, open_machine, print_banner
from simos.shell import Shell


class NeedInput(Exception):
    def __init__(self, prompt: str, secret: bool):
        super().__init__(prompt)
        self.prompt = prompt
        self.secret = secret


class WebShell(Shell):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.answers: list[str] = []

    def ask_secret(self, prompt: str, given: str | None) -> str:
        if given is not None:
            return super().ask_secret(prompt, given)
        if self.answers:
            return self.answers.pop(0)
        raise NeedInput(prompt, True)

    def ask_line(self, prompt: str) -> str:
        if self.answers:
            return self.answers.pop(0)
        raise NeedInput(prompt, False)

    def do_exit(self, arg):
        self._ok("no navegador o console não fecha: use 'logout', 'reboot' ou o botão 'Nova máquina'. "
                 "A máquina já está salva no navegador.")
        return False

    do_quit = do_exit


class WebSession:
    def __init__(self, image: str = "/persist/simos.img", width: int = 100):
        self.buffer = io.StringIO()
        self.console = Console(file=self.buffer, force_terminal=True, color_system="truecolor",
                               width=max(40, width), highlight=False)
        args = build_parser().parse_args(["--image", image])
        try:
            kernel, path = open_machine(args, self.console)
        except Exception as e:  # imagem de versão antiga ou corrompida: começa do zero
            self.console.print(Text(f"aviso: não foi possível abrir a imagem salva ({e}); criando uma máquina nova",
                                    style="yellow"))
            args.new = True
            kernel, path = open_machine(args, self.console)
        self.shell = WebShell(kernel, path, self.console)
        self.pending: dict | None = None
        print_banner(self.console, kernel, path, self.shell)

    # ------------------------------------------------------------ utilidades
    def _take(self) -> str:
        out = self.buffer.getvalue()
        self.buffer.seek(0)
        self.buffer.truncate()
        return out

    def output(self) -> str:
        return self._take()

    def resize(self, width: int) -> None:
        self.console.width = max(40, int(width))

    def prompt(self) -> str:
        s = self.shell.session
        if s is None:
            return json.dumps({"user": None, "path": "", "root": False})
        return json.dumps({"user": s.name, "path": self.shell.cwd_path, "root": s.is_root})

    # ------------------------------------------------------------ execução
    def run(self, line: str) -> str:
        self.pending = {"line": line, "answers": [], "shown": 0}
        return self._attempt()

    def demo(self, name: str) -> str:
        """Botão 'Executar' da página: como 'python main.py roteiro.txt', o roteiro começa num console de root."""
        sh = self.shell
        if sh.session is None or not sh.session.is_root:
            sh.session = sh.root_credentials()
            sh.cwd = 0
            self.console.print(Text("[roteiro] console reiniciado como root (MODO_KERNEL), como na execução de "
                                    "roteiros pelo terminal", style="dim"))
        return self.run(f"source demos/{name}")

    def answer(self, text: str) -> str:
        if self.pending is None:
            return json.dumps({"out": "", "ask": None})
        self.pending["answers"].append(text)
        return self._attempt()

    def cancel(self) -> None:
        self.pending = None
        self.shell.answers = []
        self._take()

    def _attempt(self) -> str:
        p = self.pending
        sh = self.shell
        sh.answers = list(p["answers"])
        leftover = self._take()  # avisos impressos antes do comando (ex.: demo) saem só na 1ª tentativa
        before = leftover if p["shown"] == 0 else ""
        try:
            stop = sh.onecmd(p["line"])
            sh.postcmd(stop, p["line"])
        except NeedInput as e:
            out = self._take()
            new, p["shown"] = out[p["shown"]:], len(out)
            return json.dumps({"out": before + new, "ask": e.prompt, "secret": e.secret})
        except Exception as e:  # erro interno: mostra e mantém o console vivo
            self.console.print(Text(f"erro interno do simulador: {e!r}", style="bold red"))
            self.console.print(Text(traceback.format_exc(), style="dim red"))
        out = before + self._take()[p["shown"]:]
        self.pending = None
        return json.dumps({"out": out, "ask": None})

    # ------------------------------------------------------------ autocompletar (Tab)
    def complete(self, line: str) -> str:
        sh = self.shell
        stripped = line.lstrip()
        if " " not in stripped:
            names = sorted({n[3:] for n in sh.get_names()
                            if n.startswith("do_") and n != "do_EOF" and n[3:].startswith(stripped)})
            return json.dumps({"start": len(line) - len(stripped), "items": names, "command": True})
        text = line.rsplit(" ", 1)[1]
        start = len(line) - len(text)
        if stripped.split()[0] == "source":  # roteiros ficam no "computador hospedeiro", não no disco simulado
            head, _, prefix = text.rpartition("/")
            folder = head or "."
            try:
                entries = sorted(os.listdir(folder))
            except OSError:
                entries = []
            items = [(head + "/" if head else "") + e + ("/" if os.path.isdir(os.path.join(folder, e)) else "")
                     for e in entries if e.startswith(prefix) and not e.startswith((".", "__"))]
        else:
            items = sh.completedefault(text, line, start, len(line)) or []
        return json.dumps({"start": start, "items": items, "command": False})
