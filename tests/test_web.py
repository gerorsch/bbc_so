"""Testes da ponte web (webapp.py), executados no CPython. Rodar com:  python -m unittest -v"""

import json
import os
import re
import tempfile
import unittest

from simos.security import crypto
from webapp import WebSession

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def setUpModule():
    crypto.PASSWORD_ITERATIONS = crypto.FILE_KEY_ITERATIONS = 1000


class WebSessionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.image = os.path.join(self.tmp.name, "simos.img")
        self.s = WebSession(self.image, 120)
        self.banner = ANSI.sub("", self.s.output())
        self.run_cmd("io_trace off")

    def tearDown(self):
        self.tmp.cleanup()

    def result(self, raw: str) -> dict:
        d = json.loads(raw)
        d["out"] = ANSI.sub("", d["out"])
        return d

    def run_cmd(self, line: str) -> dict:
        return self.result(self.s.run(line))

    def test_boot_creates_and_saves_machine(self):
        self.assertIn("SimOS", self.banner)
        self.assertTrue(os.path.exists(self.image))
        self.assertEqual(json.loads(self.s.prompt()), {"user": "root", "path": "/", "root": True})

    def test_password_prompt_is_answered_and_command_rerun(self):
        self.run_cmd("useradd ana --password ana123")
        self.run_cmd("logout")
        r = self.run_cmd("login ana")
        self.assertEqual((r["ask"], r["secret"]), ("Senha: ", True))
        r = self.result(self.s.answer("ana123"))
        self.assertIsNone(r["ask"])
        self.assertIn("Autenticado com sucesso", r["out"])
        self.assertNotIn("ana123", r["out"])
        self.assertEqual(json.loads(self.s.prompt())["user"], "ana")

    def test_multiple_prompts_do_not_duplicate_output(self):
        self.run_cmd("useradd ana --password ana123")
        self.run_cmd("login --user ana --password ana123")
        asks = [self.run_cmd("passwd")["ask"]]
        for answer in ("ana123", "nova1"):
            asks.append(self.result(self.s.answer(answer))["ask"])
        r = self.result(self.s.answer("nova1"))
        self.assertEqual(asks, ["Senha atual: ", "Nova senha: ", "Repita a senha: "])
        self.assertEqual(r["out"].count("senha de 'ana' atualizada"), 1)
        self.run_cmd("logout")
        self.assertIn("Autenticado", self.run_cmd("login --user ana --password nova1")["out"])

    def test_confirmation_and_cancel(self):
        self.run_cmd("mkdir /dados")
        r = self.run_cmd("format --blocks 32")
        self.assertFalse(r["secret"])
        self.assertIn("Confirmar", r["ask"])
        self.assertIn("formatação cancelada", self.result(self.s.answer("n"))["out"])
        self.run_cmd("sudo ls")  # o comando seguinte começa limpo
        r = self.run_cmd("login ana")
        self.s.cancel()
        self.assertIsNone(self.s.pending)
        self.assertIn("dados/", self.run_cmd("ls /")["out"])

    def test_machine_survives_reload(self):
        self.run_cmd("mkdir /persistente")
        again = WebSession(self.image, 120)
        again.output()
        self.assertIn("persistente/", ANSI.sub("", json.loads(again.run("ls /"))["out"]))

    def test_demo_runs_as_root(self):
        self.run_cmd("useradd ana --password ana123")
        self.run_cmd("login --user ana --password ana123")
        out = self.result(self.s.demo("etapa1_indexada.txt"))["out"]
        self.assertIn("console reiniciado como root", out)
        self.assertNotIn("[NEGADO]", out)
        self.assertIn("Máquina montada", out)

    def test_completion(self):
        c = json.loads(self.s.complete("create_pr"))
        self.assertEqual(c["items"], ["create_process"])
        c = json.loads(self.s.complete("cat /etc/sha"))
        self.assertEqual(c["items"], ["/etc/shadow"])
        c = json.loads(self.s.complete("source demos/etapa5_p"))
        self.assertEqual(c["items"], ["demos/etapa5_processos.txt"])

    def test_exit_does_not_stop_console(self):
        self.assertIn("não fecha", self.run_cmd("exit")["out"])
        self.assertIn("/", self.run_cmd("pwd")["out"])


if __name__ == "__main__":
    unittest.main()
