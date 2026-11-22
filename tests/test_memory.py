"""Testes da Etapa 4 (gerência de memória). Rodar com:  python -m unittest -v"""

import io
import os
import tempfile
import unittest

from rich.console import Console

from simos.fs.errors import BusyError, FSError
from simos.kernel import HardwareConfig, Kernel
from simos.mem.contiguous import ContiguousAllocError
from simos.mem.manager import OutOfMemoryError
from simos.mem.replacement import simulate
from simos.mem.swap import SWAP_MAGIC
from simos.proc.process import ProcessError
from simos.security import crypto
from simos.shell import Shell

KB, MB = 1024, 1024 * 1024
TEXTBOOK = [7, 0, 1, 2, 0, 3, 0, 4, 2, 3, 0, 3, 2, 1, 2, 0, 1, 7, 0, 1]  # Silberschatz, cap. 10
BELADY = [1, 2, 3, 4, 1, 2, 5, 1, 2, 3, 4, 5]


def setUpModule():
    crypto.PASSWORD_ITERATIONS = crypto.FILE_KEY_ITERATIONS = 1000


def machine(**hw) -> Kernel:
    cfg = dict(block_size=4 * KB, blocks=96)
    cfg.update(hw)
    k = Kernel.create(HardwareConfig(**cfg), "indexed")
    k.io.dispatch()
    return k


def root(k):
    return k.accounts.credentials("root")


def fill(k, proc, pages, write=True):
    for p in pages:
        r = k.access(proc, p * k.memory.page_size, "w" if write else "r", f"{proc.name}:{p}".encode() if write else None)
        assert not r.violation, r.violation
    return r


class TestReservedArea(unittest.TestCase):
    """Exemplo 4.1: alocação contígua, fragmentação externa e compactação."""

    def setUp(self):
        self.k = machine()
        cred = root(self.k)
        for name, size in (("Kernel_DiskDriver", 512), ("Kernel_NetDriver", 1024), ("Kernel_CryptoEngine", 512)):
            self.k.spawn(name, "critical", size * KB, cred)

    def region(self, name):
        return self.k.procs.get(name).region

    def test_example_4_1_addresses(self):
        self.assertEqual((self.region("Kernel_DiskDriver").start, self.region("Kernel_DiskDriver").end),
                         (1 * MB, 1.5 * MB))
        self.assertEqual(self.region("Kernel_NetDriver").start, 1.5 * MB)
        self.assertEqual(self.region("Kernel_CryptoEngine").end, 3 * MB)

    def test_external_fragmentation_diagnosis(self):
        self.k.kill(self.k.procs.get("Kernel_NetDriver"))
        f = self.k.memory.reserved.fragmentation()
        self.assertEqual((f.free, f.largest, f.holes), (2 * MB, 1 * MB, 2))
        self.assertTrue(f.fragmented)
        self.assertEqual(f.failing_request, 1536 * KB)
        with self.assertRaises(ContiguousAllocError) as cm:
            self.k.spawn("Grande", "critical", 1536 * KB, root(self.k))
        self.assertTrue(cm.exception.fragmented)

    def test_compaction_relocates_and_preserves_content(self):
        self.k.kill(self.k.procs.get("Kernel_NetDriver"))
        mm = self.k.memory
        crypto_region = self.region("Kernel_CryptoEngine")
        before = mm.ram.read(crypto_region.start, crypto_region.size)
        moves = mm.compact_reserved()
        self.assertEqual([(m.region.name, m.old, m.new) for m in moves], [("Kernel_CryptoEngine", 2.5 * MB, 1.5 * MB)])
        self.assertTrue(all(m.preserved for m in moves))
        self.assertEqual(mm.ram.read(crypto_region.start, crypto_region.size), before)
        f = mm.reserved.fragmentation()
        self.assertEqual((f.holes, f.largest), (1, 2 * MB))
        self.k.spawn("Grande", "critical", 1536 * KB, root(self.k))  # agora cabe

    def test_fit_strategies(self):
        mm = self.k.memory
        self.k.kill(self.k.procs.get("Kernel_NetDriver"))  # lacunas: 1 MB em 1.5 MB e 1 MB em 3.0 MB
        self.k.kill(self.k.procs.get("Kernel_DiskDriver"))  # lacuna de 1.5 MB em 1.0 MB
        self.assertEqual(mm.reserved.choose(512 * KB, "first").start, 1 * MB)
        self.assertEqual(mm.reserved.choose(512 * KB, "best").start, 3 * MB)
        self.assertEqual(mm.reserved.choose(512 * KB, "worst").start, 1 * MB)

    def test_base_limit_translation_and_violation(self):
        proc = self.k.procs.get("Kernel_DiskDriver")
        r = self.k.access(proc, 0x100, "r")
        self.assertEqual(r.paddr, 1 * MB + 0x100)
        r = self.k.access(proc, 512 * KB, "r")
        self.assertTrue(r.killed)
        self.assertNotIn(proc.pid, self.k.procs.procs)

    def test_kernel_base_cannot_be_terminated(self):
        with self.assertRaises(ProcessError):
            self.k.kill(self.k.procs.procs[0])


class TestPaging(unittest.TestCase):
    """Exemplo 4.2: páginas, fragmentação interna, tradução, page fault e LRU."""

    def test_page_count_and_internal_fragmentation(self):
        k = machine()
        p = k.spawn("App_Navegador", "normal", 10 * KB, root(k))
        self.assertEqual([e.used for e in p.space.pages], [4096, 4096, 2048])
        self.assertEqual(p.space.internal_fragmentation, 2048)
        self.assertEqual(k.memory.free_frames, k.memory.n_frames)  # alocação por demanda

    def test_translation(self):
        k = machine()
        p = k.spawn("App", "normal", 12 * KB, root(k))
        first = k.memory.access(p, 4096 + 10, "t")
        self.assertTrue(first.fault)
        second = k.memory.access(p, 4096 + 10, "t")
        self.assertTrue(second.hit)
        self.assertEqual(second.paddr, k.memory.dynamic_base + second.frame * 4096 + 10)

    def test_lru_evicts_least_recently_used_to_swap(self):
        k = machine()
        k.memory.swapon("/swapfile", 64 * KB)
        cred = root(k)
        editor = k.spawn("App_Editor", "normal", 128 * KB, cred)
        nav = k.spawn("App_Navegador", "normal", 10 * KB, cred)
        k.access(editor, 0, "w", b"rascunho")  # t=1
        fill(k, editor, range(1, k.memory.n_frames))  # enche a RAM
        r = k.access(nav, 2 * 4096, "r")
        self.assertTrue(r.ram_full)
        vproc, vpage, _, action = r.victim
        self.assertEqual((vproc.name, vpage, action), ("App_Editor", 0, "swap"))
        self.assertFalse(editor.space.pages[0].present)
        self.assertIsNotNone(editor.space.pages[0].swap_slot)
        back = k.access(editor, 0, "r")
        self.assertEqual(back.source, "swap")
        self.assertTrue(back.data.startswith(b"rascunho"))

    def test_clean_pages_are_discarded_without_io(self):
        k = machine()
        p = k.spawn("Leitor", "normal", 160 * KB, root(k))
        fill(k, p, range(k.memory.n_frames), write=False)  # zero-fill, nada modificado
        k.io.dispatch()
        r = k.access(p, k.memory.n_frames * 4096, "r")
        self.assertEqual(r.victim[3], "descartada")
        self.assertIsNone(k.io.dispatch())  # nenhuma E/S: página limpa e zero-fill

    def test_no_swap_and_all_dirty_is_out_of_memory(self):
        k = machine()
        p = k.spawn("Guloso", "normal", 160 * KB, root(k))
        fill(k, p, range(k.memory.n_frames))
        with self.assertRaises(OutOfMemoryError):
            k.access(p, k.memory.n_frames * 4096, "r")

    def test_segfault_and_protection_kill_process(self):
        k = machine()
        p = k.spawn("App", "normal", 8 * KB, root(k))
        r = k.access(p, 5 * 4096, "r")
        self.assertTrue(r.killed)
        self.assertIn("falha de segmentação", r.violation)
        with self.assertRaises(ProcessError):
            k.procs.get("App")

    def test_terminate_frees_frames_and_swap(self):
        k = machine()
        k.memory.swapon("/swapfile", 64 * KB)
        p = k.spawn("App", "normal", 160 * KB, root(k))
        fill(k, p, range(k.memory.n_frames + 4))
        self.assertEqual(k.memory.swap.used, 4)
        freed = k.kill(p)
        self.assertEqual(freed, {"frames": k.memory.n_frames, "slots": 4})
        self.assertEqual((k.memory.free_frames, k.memory.swap.used), (k.memory.n_frames, 0))


class TestReplacementAlgorithms(unittest.TestCase):
    def test_textbook_fault_counts(self):
        expected = {"fifo": 15, "lru": 12, "opt": 9}
        for alg, faults in expected.items():
            with self.subTest(alg=alg):
                self.assertEqual(simulate(alg, TEXTBOOK, 3).total_faults, faults)

    def test_belady_anomaly_with_fifo(self):
        self.assertEqual(simulate("fifo", BELADY, 3).total_faults, 9)
        self.assertEqual(simulate("fifo", BELADY, 4).total_faults, 10)
        self.assertLessEqual(simulate("lru", BELADY, 4).total_faults, simulate("lru", BELADY, 3).total_faults)

    def test_second_chance_spares_referenced_page(self):
        # A 1ª volta do ponteiro zera os bits R; a página 2, usada de novo, ganha outra chance.
        refs = [1, 2, 3, 4, 2, 5]
        self.assertEqual(simulate("clock", refs, 3).victims[-1], 3)
        self.assertEqual(simulate("fifo", refs, 3).victims[-1], 2)

    def test_opt_is_lower_bound(self):
        for frames in (2, 3, 4):
            opt = simulate("opt", TEXTBOOK, frames).total_faults
            for alg in ("fifo", "lru", "clock"):
                self.assertLessEqual(opt, simulate(alg, TEXTBOOK, frames).total_faults)

    def test_kernel_policies(self):
        for policy, victim in (("fifo", 1), ("lru", 2), ("clock", 2)):
            with self.subTest(policy=policy):
                k = machine()
                k.memory.set_policy(policy)
                k.memory.swapon("/swapfile", 64 * KB)
                p = k.spawn("App", "normal", 160 * KB, root(k))
                n = k.memory.n_frames
                fill(k, p, range(n + 1))  # a página n expulsa a página 0
                k.access(p, 1 * 4096, "r")  # página 1 volta a ser usada (R=1)
                r = k.access(p, (n + 1) * 4096, "r")
                self.assertEqual(r.victim[1], victim)


class TestSwapIntegration(unittest.TestCase):
    def test_swap_file_lives_in_fs_and_is_encrypted(self):
        k = machine()
        k.memory.swapon("/swapfile", 64 * KB)
        node = k.fs.resolve("/swapfile")
        self.assertTrue(node.is_swap)
        self.assertEqual((node.mode & 0o777, node.uid), (0o600, 0))
        self.assertIn("/swapfile  swap", k.fs.read("/etc/fstab").decode())
        self.assertEqual(k.fs.read("/swapfile")[:len(SWAP_MAGIC)], SWAP_MAGIC)
        p = k.spawn("Segredo", "normal", 160 * KB, root(k))
        k.access(p, 0, "w", b"senha-ultra-secreta")
        fill(k, p, range(1, k.memory.n_frames + 1))
        slot = p.space.pages[0].swap_slot
        raw = b"".join(k.fs.volume.read_block(b) for b in k.memory.swap.blocks(slot))
        self.assertNotIn(b"senha-ultra-secreta", raw)  # no disco só há texto cifrado
        self.assertTrue(k.access(p, 0, "r").data.startswith(b"senha-ultra-secreta"))

    def test_swap_generates_scheduled_io(self):
        k = machine()
        k.memory.swapon("/swapfile", 64 * KB)
        p = k.spawn("App", "normal", 160 * KB, root(k))
        fill(k, p, range(k.memory.n_frames))
        k.io.dispatch()
        fill(k, p, [k.memory.n_frames])
        report = k.io.dispatch()
        tags = [r.tag for b in report.batches for r in b.requests]
        self.assertTrue(any(t.startswith("swap: saída da página 0") for t in tags))
        self.assertTrue(any("tabela de integridade" in t for t in tags))

    def test_busy_files_cannot_be_changed(self):
        k = machine()
        k.memory.swapon("/swapfile", 64 * KB)
        with self.assertRaises(BusyError):
            k.fs.remove("/swapfile")
        k.fs.mkdir("/bin")
        k.fs.create("/bin/app", b"codigo" * 1000, mode=0o755)
        node = k.fs.resolve("/bin/app")
        p = k.spawn("App", "normal", 4 * KB, root(k), program=(node.id, "/bin/app", node.size))
        with self.assertRaises(BusyError):
            k.fs.write("/bin/app", b"virus")
        r = k.access(p, 0, "x")
        self.assertEqual(r.source, "arquivo")
        self.assertTrue(r.data.startswith(b"codigo"))
        self.assertTrue(k.access(p, 0, "w", b"x").killed)  # código é r-x
        k.fs.write("/bin/app", b"nova versao")  # sem processos, o executável pode mudar

    def test_swap_survives_reboot_via_fstab_but_content_does_not(self):
        k = machine()
        k.memory.swapon("/swapfile", 64 * KB)
        p = k.spawn("App", "normal", 8 * KB, root(k))
        fill(k, p, [0])
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "m.img")
            k.save(path)
            again = Kernel.load(path)
        self.assertEqual([q.pid for q in again.procs], [0])  # RAM volátil
        self.assertIsNotNone(again.memory.swap)
        self.assertEqual(again.memory.swap.used, 0)
        self.assertIn("swap ativado", again.boot_log[0])

    def test_swapoff_brings_pages_back(self):
        k = machine()
        k.memory.swapon("/swapfile", 64 * KB)
        p = k.spawn("App", "normal", 160 * KB, root(k))
        fill(k, p, range(k.memory.n_frames + 2))
        k.kill(k.spawn("Tmp", "normal", 4 * KB, root(k)))
        q = k.spawn("Livre", "normal", 4 * KB, root(k))
        with self.assertRaises(FSError):
            k.memory.swapoff()  # 2 páginas no swap, 0 molduras livres
        k.kill(q)
        k.kill(p)
        self.assertEqual(k.memory.swapoff()["restored"], 0)
        self.assertNotIn("swap", k.fs.read("/etc/fstab").decode().split("\n", 2)[2])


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

    def test_critical_process_requires_kernel_mode(self):
        self.run_cmd('login --user carlos --password c123')
        self.run_cmd('create_process --name Drv --size 64KB --type critical')
        self.assertIn("privilegiada", self.sh.last_error)
        self.assertIsNone(self.run_cmd('create_process --name Meu --size 8KB'))
        self.run_cmd('login --user root --password root')
        self.run_cmd('create_process --name DoRoot --size 8KB')
        self.run_cmd('login --user carlos --password c123')
        self.run_cmd('terminate_process --name DoRoot')
        self.assertIn("pertence a 'root'", self.sh.last_error)
        self.assertIsNone(self.run_cmd('terminate_process --name Meu'))

    def test_example_commands_run(self):
        for line in ('create_process --name "Kernel_DiskDriver" --size 512KB --type critical',
                     'memory_status --reserved', 'memory_compact --reserved',
                     'create_process --name "App_Navegador" --size 10KB --type normal',
                     'translate_address --process App_Navegador --page 1',
                     'execute_step --process App_Navegador --instruction "LOAD_DATA Página 2"',
                     'execute_step --process App_Navegador --instruction "STORE_DATA Página 0 \'oi\'"',
                     'access_pages --process App_Navegador --pages "0 1 2 0"', 'page_table --process App_Navegador',
                     'page_simulate --all --frames 3,4 7 0 1 2 0 3 0 4', 'memory_status', 'ps', 'mem_report'):
            with self.subTest(line=line):
                self.assertIsNone(self.run_cmd(line))
        out = self.out.getvalue()
        self.assertIn("Alocado de forma contígua na Área Reservada: [1.0 MB até 1.5 MB] (512 KB)", out)
        self.assertIn("Cálculo de Páginas  : 10 KB / 4 KB = 2.5 -> Requer 3 Páginas Lógicas (Páginas 0, 1 e 2).", out)
        self.assertIn("Fragmentação Interna Total: 2048 Bytes de desperdício na Página Lógica 2.", out)
        self.assertIn("[PAGE FAULT DETECTADO]: Página Lógica 2 ausente na RAM!", out)


if __name__ == "__main__":
    unittest.main()
