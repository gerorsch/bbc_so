"""Testes da Etapa 5 (processos, escalonamento e concorrência). Rodar com:  python -m unittest -v"""

import io
import os
import tempfile
import unittest

from rich.console import Console

from simos.kernel import HardwareConfig, Kernel
from simos.proc.process import ProcessError
from simos.proc.thread import BLOCKED, DONE, NEW, READY, RUNNING, parse_syscalls
from simos.security import crypto
from simos.shell import Shell

KB = 1024


def setUpModule():
    crypto.PASSWORD_ITERATIONS = crypto.FILE_KEY_ITERATIONS = 1000


def machine(**hw) -> Kernel:
    cfg = dict(block_size=4 * KB, blocks=96)
    cfg.update(hw)
    k = Kernel.create(HardwareConfig(**cfg), "indexed")
    k.io.dispatch()
    return k


def spawn(k, name, burst, prio=1, size=32 * KB, **kw):
    return k.spawn(name, "normal", size, k.accounts.credentials("root"), burst=burst, priority=prio, **kw)


def example_5_4(k):
    web = spawn(k, "App_Web", 8, 1, syscalls="read_disk at 3ms (duration: 4ms)")
    batch = spawn(k, "App_Batch", 4, 1)
    render = spawn(k, "App_Render", 5, 2)
    k.scheduler.configure("priority_rr", 2)
    return web, batch, render


class TestPriorityRoundRobin(unittest.TestCase):
    def test_timeline_and_metrics(self):
        k = machine()
        web, batch, render = example_5_4(k)
        k.scheduler.run()
        timeline = [(s.start, s.end, s.thread.proc.name) for s in k.scheduler.segments]
        self.assertEqual(timeline, [(0, 2, "App_Web"), (2, 4, "App_Batch"), (4, 5, "App_Web"), (5, 7, "App_Batch"),
                                    (7, 9, "App_Render"), (9, 11, "App_Web"), (11, 13, "App_Web"),
                                    (13, 14, "App_Web"), (14, 16, "App_Render"), (16, 17, "App_Render")])
        rows = {m.thread.proc.name: m for m in k.scheduler.metrics()}
        self.assertEqual({n: (m.wait, m.turnaround) for n, m in rows.items()},
                         {"App_Web": (2, 14), "App_Batch": (3, 7), "App_Render": (12, 17)})
        for m in rows.values():  # WT = TAT − burst − tempo bloqueado
            self.assertEqual(m.wait, m.turnaround - m.burst - m.blocked)
        summary = k.scheduler.summary(k.scheduler.metrics())
        self.assertEqual(summary["util"], 100.0)
        self.assertEqual(k.scheduler.stats["switches"], 7)

    def test_lifecycle_and_syscall_blocking(self):
        k = machine()
        web, _, _ = example_5_4(k)
        self.assertEqual(web.state, READY)
        k.scheduler.run(5)  # 0-2 App_Web, 2-4 App_Batch, 4-5 App_Web: completa 3 ms de CPU -> syscall
        self.assertEqual(web.state, BLOCKED)
        self.assertEqual(web.threads[0].blocked_until, 9)  # bloqueou em t=5 (3 ms de CPU) por 4 ms
        k.scheduler.run()
        states = [(old, new) for _, old, new, _ in web.threads[0].history]
        for step in ((NEW, READY), (READY, RUNNING), (RUNNING, BLOCKED), (BLOCKED, READY), (RUNNING, DONE)):
            self.assertIn(step, states)
        self.assertEqual(web.state, DONE)

    def test_higher_priority_arrival_preempts(self):
        k = machine()
        low = spawn(k, "Lento", 6, 3)
        high = spawn(k, "Urgente", 2, 0, arrival=2)
        k.scheduler.configure("priority_rr", 4)
        k.scheduler.run()
        self.assertEqual(high.threads[0].first_run, 2)
        self.assertEqual(k.scheduler.stats["preemptions"], 1)
        self.assertEqual(low.threads[0].completion, 8)

    def test_aging_prevents_starvation(self):
        k = machine()
        spawn(k, "Fominha", 3, 5)
        for i in range(3):
            spawn(k, f"Alta{i}", 6, 1)
        k.scheduler.configure("priority_rr", 2, aging=2)
        k.scheduler.run()
        starving = k.procs.get("Fominha").threads[0]
        self.assertTrue(any(e.kind == "aging" for e in k.scheduler.events))
        self.assertLess(starving.completion, 21)  # sem aging ela só rodaria depois de t=18


class TestOtherAlgorithms(unittest.TestCase):
    def run_alg(self, alg, bursts, quantum=2):
        k = machine()
        for i, b in enumerate(bursts):
            spawn(k, f"P{i}", b, 1)
        k.scheduler.configure(alg, quantum)
        k.scheduler.run()
        return [s.thread.proc.name for s in k.scheduler.segments]

    def test_fcfs_sjf_rr(self):
        self.assertEqual(self.run_alg("fcfs", [5, 1, 2]), ["P0", "P1", "P2"])
        self.assertEqual(self.run_alg("sjf", [5, 1, 2]), ["P1", "P2", "P0"])
        self.assertEqual(self.run_alg("rr", [3, 3], quantum=1), ["P0", "P1", "P0", "P1", "P0", "P1"])


class TestConcurrency(unittest.TestCase):
    def test_mutex_blocks_second_thread_and_hands_off(self):
        k = machine()
        p = spawn(k, "App_Render", 5, 2, threads=2, criticals="Buffer_Video at 0ms for 3ms")
        k.scheduler.configure("priority_rr", 2)
        inside_max = 0
        while k.scheduler.step() is not None:
            inside = [t for t in p.threads if t.in_critical()]
            inside_max = max(inside_max, len(inside))
        self.assertEqual(inside_max, 1)  # exclusão mútua
        t1, t2 = p.threads
        self.assertGreater(t2.blocked_mutex, 0)
        kinds = [e.kind for e in k.scheduler.events]
        self.assertIn("mutex_wait", kinds)
        self.assertIn("mutex_grant", kinds)
        self.assertEqual(p.state, DONE)

    def test_deadlock_detected_and_recovered(self):
        k = machine()
        # A: trava X, depois Y | B: trava Y, depois X  (ordem inversa = espera circular)
        a = spawn(k, "Banco_A", 6, 1, criticals="Conta_X at 0ms for 4ms; Conta_Y at 2ms for 1ms")
        b = spawn(k, "Banco_B", 6, 2, criticals="Conta_Y at 0ms for 4ms; Conta_X at 2ms for 1ms")
        k.scheduler.configure("rr", 1)
        k.scheduler.run()
        self.assertEqual(k.scheduler.stats["deadlocks"], 1)
        self.assertEqual((a.state, b.state), ("CONCLUÍDO", "ENCERRADO"))  # vítima: menor prioridade
        self.assertFalse(any(m.locked for m in k.scheduler.mutexes.values()))

    def test_random_syscalls_are_reproducible(self):
        def events():
            k = machine()
            spawn(k, "App_Render", 12, 2, syscalls="random(0.4)")
            k.scheduler.run()
            return [(e.t, e.kind) for e in k.scheduler.events if e.kind in ("random", "io_done")]

        first = events()
        self.assertTrue(first)
        self.assertEqual(first, events())

    def test_syscall_parsing(self):
        calls, rand = parse_syscalls("read_disk at 3ms (duration: 4ms); write_disk /tmp/x.log at 1ms; random")
        self.assertEqual([(c.kind, c.at, c.duration, c.file) for c in calls],
                         [("write_disk", 1, 4, "/tmp/x.log"), ("read_disk", 3, 4, None)])
        self.assertIsNotNone(rand)
        with self.assertRaises(ProcessError):
            parse_syscalls("format_disk at 1ms")


class TestIntegration(unittest.TestCase):
    def test_each_instruction_references_virtual_memory(self):
        k = machine()
        p = spawn(k, "App_Web", 6, 1, refs=[2, 7, 4])
        steps = k.scheduler.run()
        self.assertEqual(p.stats["refs"], 6)  # 1 instrução = 1 referência à memória
        self.assertEqual([s.info["page"] for s in steps], [2, 7, 4, 2, 7, 4])
        self.assertEqual([s.info["result"].hit for s in steps], [False] * 3 + [True] * 3)
        self.assertIsNone(p.space)  # ao terminar, a memória é devolvida
        self.assertEqual(k.memory.free_frames, k.memory.n_frames)

    def test_page_reference_out_of_range_kills_thread(self):
        k = machine()
        p = spawn(k, "Bugado", 5, 1, size=8 * KB, refs=[0, 9])
        k.scheduler.run()
        self.assertEqual(p.state, "ENCERRADO")
        self.assertIn("SIGSEGV", p.threads[0].end_reason)

    def test_file_syscalls_use_acl_and_generate_io(self):
        k = machine()
        k.accounts.add_user("carlos", "c123")
        k.accounts.save()
        k.fs.create("/dados.txt", b"x" * 6000, mode=0o644)
        k.io.dispatch()
        cred = k.accounts.credentials("carlos")
        ok = k.spawn("Leitor", "normal", 16 * KB, cred, burst=4, syscalls="read_disk /dados.txt at 1ms")
        bad = k.spawn("Bisbilhoteiro", "normal", 16 * KB, cred, burst=4, syscalls="read_disk /etc/shadow at 1ms")
        k.scheduler.run()
        denied = [e for e in k.scheduler.events if e.kind == "syscall_denied"]
        self.assertEqual(len(denied), 1)
        self.assertIn("EACCES", denied[0].text)
        self.assertEqual(bad.threads[0].blocked_io, 0)  # syscall negada não bloqueia
        self.assertEqual(ok.threads[0].blocked_io, 4)
        tags = [r.tag for b in k.io.dispatch().batches for r in b.requests]
        self.assertTrue(any("/dados.txt" in t for t in tags))

    def test_settings_survive_reboot(self):
        k = machine()
        k.scheduler.configure("rr", 3)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "m.img")
            k.save(path)
            again = Kernel.load(path)
        self.assertEqual((again.scheduler.algorithm, again.scheduler.quantum), ("rr", 3))


class TestShell(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        k = machine()
        k.accounts.add_user("carlos", "c123")
        k.accounts.save()
        self.out = io.StringIO()
        self.sh = Shell(k, os.path.join(self.tmp.name, "m.img"), Console(file=self.out, width=120),
                        interactive=False)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cmd(self, line):
        self.sh.onecmd(line)
        self.sh.postcmd(False, line)
        return self.sh.last_error

    def test_examples_run(self):
        for line in ('create_process --name "App_Web" --burst 8ms --priority 1 '
                     '--syscall "read_disk at 3ms (duration: 4ms)"',
                     'create_process --name "App_Render" --burst 5ms --priority 2 --syscall "random" --threads 2 '
                     '--critical "Buffer_Video at 0ms for 3ms"',
                     'create_process --name "App_Batch" --burst 4ms --priority 1',
                     'run_simulation --process App_Web --steps 5', 'sched_status',
                     'schedule --algorithm Priority_RR --quantum 2ms', 'metrics', 'mutex_status',
                     'proc_info --process App_Render', 'sched_compare', 'ps'):
            with self.subTest(line=line):
                self.assertIsNone(self.run_cmd(line))
        out = self.out.getvalue()
        self.assertIn("[CRIAÇÃO DE PROCESSO] PID: 100 | Nome: App_Web | Prioridade: 1 (Alta)", out)
        self.assertIn("Syscall/I/O  : Evento Aleatório Habilitado", out)
        self.assertIn("[SYSCALL DETECTADA]: PID 100 atingiu a instrução de leitura de disco", out)
        self.assertIn("Tempo Médio de Espera (AWT)", out)

    def test_user_cannot_change_cpu_policy(self):
        self.run_cmd("login --user carlos --password c123")
        self.run_cmd("schedule --algorithm fcfs")
        self.assertIn("privilegiada", self.sh.last_error)
        self.assertIsNone(self.run_cmd('create_process --name Meu --burst 3ms --priority 2'))
        self.assertIsNone(self.run_cmd("schedule"))


if __name__ == "__main__":
    unittest.main()
