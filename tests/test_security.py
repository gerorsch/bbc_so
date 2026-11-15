"""Testes da Etapa 3 (segurança). Rodar com:  python -m unittest -v"""

import io
import os
import tempfile
import unittest

from rich.console import Console

from simos.fs.errors import CorruptImageError, FSError
from simos.fs.integrity import IntegrityError
from simos.kernel import HardwareConfig, Kernel
from simos.security import crypto
from simos.security.acl import AccessDenied, PrivilegeError, R, W, X, decide, mode_string, parse_mode
from simos.security.antivirus import SIGNATURES_PATH
from simos.security.audit import LOG_PATH
from simos.security.monitor import EncryptedContent
from simos.shell import Shell

KB = 1024
EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


def setUpModule():
    # O número de iterações fica gravado em cada hash; nos testes usamos poucas para ganhar tempo.
    crypto.PASSWORD_ITERATIONS = crypto.FILE_KEY_ITERATIONS = 1000


def machine(**hw) -> Kernel:
    cfg = dict(block_size=4 * KB, blocks=64)
    cfg.update(hw)
    k = Kernel.create(HardwareConfig(**cfg), "indexed")
    acc = k.accounts
    acc.add_group("devs")
    acc.add_user("carlos", "c123", group="devs")
    acc.add_user("ana", "a123", group="devs", extra=["admin"])
    acc.save()
    for name in ("carlos", "ana"):
        user = acc.user(name)
        k.fs.mkdir(user.home, uid=user.uid, gid=user.gid, mode=0o750)
    root = acc.credentials("root")
    k.monitor.mkdir(root, "/sistema", 0)
    k.monitor.create(root, "/sistema/config.sys", 0, b"porta=8080")
    k.monitor.chown(root, "/sistema/config.sys", 0, "root", "admin")
    k.monitor.chmod(root, "/sistema/config.sys", 0, "750")
    k.io.dispatch()
    return k


class TestCrypto(unittest.TestCase):
    def test_password_hash_uses_salt(self):
        h1, h2 = crypto.hash_password("segredo"), crypto.hash_password("segredo")
        self.assertNotEqual(h1, h2)
        self.assertTrue(h1.startswith("$pbkdf2-sha256$"))
        self.assertTrue(crypto.verify_password("segredo", h1))
        self.assertFalse(crypto.verify_password("Segredo", h1))

    def test_file_encryption_roundtrip_and_authentication(self):
        blob = crypto.encrypt(b"senha do cofre: 4242", "MinhaChave123")
        self.assertNotIn(b"4242", blob)
        self.assertEqual(crypto.decrypt(blob, "MinhaChave123"), b"senha do cofre: 4242")
        with self.assertRaises(crypto.CryptoError):
            crypto.decrypt(blob, "errada")
        tampered = blob[:-1] + bytes([blob[-1] ^ 1])
        with self.assertRaises(crypto.CryptoError):
            crypto.decrypt(tampered, "MinhaChave123")

    def test_mode_parsing(self):
        self.assertEqual(parse_mode("750", 0), 0o750)
        self.assertEqual(parse_mode("u+x,g-w", 0o664), 0o744)
        self.assertEqual(parse_mode("o=", 0o777), 0o770)
        self.assertEqual(mode_string(0o750, True), "drwxr-x---")
        with self.assertRaises(FSError):
            parse_mode("u+z", 0)


class TestAccessControl(unittest.TestCase):
    def setUp(self):
        self.k = machine()
        self.acc, self.mon = self.k.accounts, self.k.monitor
        self.carlos = self.acc.credentials("carlos")
        self.ana = self.acc.credentials("ana")
        self.root = self.acc.credentials("root")

    def test_example_3_1_owner_group_others(self):
        with self.assertRaises(AccessDenied) as ctx:
            self.mon.read(self.carlos, "/sistema/config.sys", 0)
        d = ctx.exception.decision
        self.assertEqual((d.owner, d.group, d.applied, d.class_bits), ("root", "admin", "outros", "---"))
        self.assertEqual(self.mon.read(self.ana, "/sistema/config.sys", 0), b"porta=8080")  # grupo admin
        self.assertEqual(self.mon.read(self.root, "/sistema/config.sys", 0), b"porta=8080")

    def test_root_needs_an_x_bit_to_execute(self):
        node = self.k.fs.resolve("/etc/passwd")
        self.assertFalse(decide(self.root, node, R | X, "/etc/passwd", "root", "root").allowed)
        self.assertTrue(decide(self.root, node, R | W, "/etc/passwd", "root", "root").allowed)

    def test_traversal_requires_x_on_every_directory(self):
        self.mon.create(self.carlos, "/home/carlos/livre.txt", 0, b"oi")
        self.mon.chmod(self.carlos, "/home/carlos/livre.txt", 0, "644")
        other = self.acc.add_user("bia", "b123")
        self.acc.save()
        bia = self.acc.credentials("bia")
        with self.assertRaises(AccessDenied):  # /home/carlos é 750 e bia não é do grupo devs
            self.mon.read(bia, "/home/carlos/livre.txt", 0)
        self.assertEqual(other.home, "/home/bia")

    def test_write_create_delete_and_chmod_rules(self):
        with self.assertRaises(AccessDenied):
            self.mon.create(self.carlos, "/sistema/novo.txt", 0, b"x")  # sem w em /sistema
        with self.assertRaises(AccessDenied):
            self.mon.remove(self.carlos, "/sistema/config.sys", 0)
        with self.assertRaises(AccessDenied):
            self.mon.chmod(self.carlos, "/sistema/config.sys", 0, "777")
        with self.assertRaises(PrivilegeError):
            self.mon.chown(self.carlos, "/home/carlos", 0, "carlos", "admin")
        f = self.mon.create(self.carlos, "/home/carlos/a.txt", 0, b"meu")
        self.assertEqual((f.uid, f.gid, f.mode), (self.carlos.uid, self.carlos.gid, 0o644))

    def test_denials_are_written_to_the_audit_log(self):
        with self.assertRaises(AccessDenied):
            self.mon.read(self.carlos, "/etc/shadow", 0)
        log = self.k.fs.read(LOG_PATH).decode()
        self.assertIn("NEGADO LEITURA em '/etc/shadow' para carlos", log)
        self.assertEqual(self.k.fs.resolve(LOG_PATH).mode, 0o640)

    def test_accounts_and_permissions_survive_reload(self):
        self.mon.chmod(self.root, "/sistema/config.sys", 0, "700")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "m.img")
            self.k.save(path)
            k2 = Kernel.load(path)
        self.assertTrue(k2.accounts.authenticate("carlos", "c123"))
        self.assertIn("ana", [m for m in k2.accounts.group("admin").members])
        node = k2.fs.resolve("/sistema/config.sys")
        self.assertEqual((node.mode, k2.accounts.group_name(node.gid)), (0o700, "admin"))


class TestEncryptionAtRest(unittest.TestCase):
    def test_blocks_hold_only_ciphertext(self):
        k = machine()
        carlos = k.accounts.credentials("carlos")
        k.monitor.create(carlos, "/home/carlos/s.txt", 0, b"PLAINTEXT-SECRET " * 50)
        node = k.monitor.encrypt_file(carlos, "/home/carlos/s.txt", 0, "MinhaChave123")
        raw = b"".join(k.volume.read_block(b) for b in k.fs.blocks_of(node)[1])
        self.assertNotIn(b"PLAINTEXT-SECRET", raw)
        self.assertTrue(node.encrypted)
        with self.assertRaises(EncryptedContent):
            k.monitor.read(carlos, "/home/carlos/s.txt", 0)
        self.assertEqual(k.monitor.read(carlos, "/home/carlos/s.txt", 0, key="MinhaChave123"),
                         b"PLAINTEXT-SECRET " * 50)
        k.monitor.write(carlos, "/home/carlos/s.txt", 0, b" + mais", key="MinhaChave123", append=True)
        self.assertTrue(k.monitor.read(carlos, "/home/carlos/s.txt", 0, key="MinhaChave123").endswith(b"+ mais"))
        k.monitor.decrypt_file(carlos, "/home/carlos/s.txt", 0, "MinhaChave123")
        self.assertFalse(k.fs.resolve("/home/carlos/s.txt").encrypted)


class TestIntegrity(unittest.TestCase):
    def tamper(self, k, path, physical):
        b = k.fs.blocks_of(k.fs.resolve(path))[1][0]
        if physical and k.raid is not None:
            disk, pblock = k.raid.locate(b)
            k.volume.write_physical(disk, pblock, b"ATAQUE".ljust(4 * KB, b"\0"), b, "ataque")
        else:
            k.volume.write_block(b, b"ATAQUE".ljust(4 * KB, b"\0"), "ataque")
        return b

    def test_single_disk_tamper_blocks_read_and_is_detected(self):
        k = machine()
        k.fs.create("/dados.txt", b"original" * 100)
        b = self.tamper(k, "/dados.txt", physical=False)
        with self.assertRaises(IntegrityError):
            k.fs.read("/dados.txt")
        report = k.antivirus.scan(k.fs.root, repair=True)
        bad = {r.path: r for r in report.results if r.bad_blocks}
        self.assertEqual(bad["/dados.txt"].bad_blocks, [b])
        self.assertTrue(bad["/dados.txt"].repair_failed)

    def test_raid_redundancy_heals_physical_tampering(self):
        for level, disks in (("1", 2), ("5", 3)):
            with self.subTest(raid=level):
                k = machine(raid=level, disks=disks, blocks=48)
                k.fs.create("/dados.txt", b"original" * 100)
                self.tamper(k, "/dados.txt", physical=True)
                self.assertEqual(k.fs.read("/dados.txt"), b"original" * 100)  # auto-correção na leitura
                self.assertTrue(k.fs.dev.alerts)
                if level == "5":
                    self.assertEqual(k.volume.scrub(), [])

    def test_antivirus_repair_fixes_unread_tampered_block(self):
        k = machine(raid="5", disks=3, blocks=48)
        self.tamper(k, "/etc/passwd", physical=True)
        first = k.antivirus.scan(k.fs.root)
        self.assertIn("/etc/passwd", [r.path for r in first.results if r.bad_blocks])
        second = k.antivirus.scan(k.fs.root, repair=True)
        self.assertIn("/etc/passwd", [r.path for r in second.results if r.healed_blocks])
        self.assertEqual([r.path for r in k.antivirus.scan(k.fs.root).results if not r.clean], [])

    def test_tampered_superblock_prevents_mount(self):
        k = machine()
        raw = bytearray(k.volume.read_block(0))
        raw[20] ^= 0xFF
        k.volume.write_block(0, bytes(raw))
        with self.assertRaises(CorruptImageError):
            from simos.fs.filesystem import FileSystem
            FileSystem.mount(k.volume)


class TestAntivirusSignatures(unittest.TestCase):
    def test_signatures_detected_and_quarantined(self):
        k = machine()
        root = k.accounts.credentials("root")
        k.monitor.create(root, "/home/carlos/eicar.com", 0, EICAR)
        k.monitor.create(root, "/home/carlos/ok.txt", 0, b"nada aqui")
        report = k.antivirus.scan(k.fs.root, quarantine=True)
        infected = {r.path: r for r in report.results if r.signatures}
        self.assertEqual(list(infected), ["/home/carlos/eicar.com"])
        self.assertEqual(infected["/home/carlos/eicar.com"].signatures, ["EICAR-Test-File"])
        moved = k.fs.resolve("/quarentena/eicar.com")
        self.assertEqual((moved.mode, moved.uid), (0, 0))
        self.assertTrue(k.fs.exists(SIGNATURES_PATH))  # a base não se detecta a si mesma


class TestShellModes(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        self.k = machine()
        with tempfile.NamedTemporaryFile(suffix=".img", delete=False) as f:
            self.image = f.name
        self.sh = Shell(self.k, self.image, Console(file=self.out, width=200), interactive=False)

    def tearDown(self):
        os.unlink(self.image)

    def run_cmd(self, line: str) -> str:
        self.out.seek(0)
        self.out.truncate()
        self.sh.postcmd(self.sh.onecmd(line), line)
        return self.out.getvalue()

    def test_user_mode_blocks_privileged_and_sudo_requires_admin(self):
        self.assertEqual(self.sh.session.mode, "MODO_KERNEL")
        self.assertIn("MODO_USUARIO", self.run_cmd("login --user carlos --password c123"))
        self.assertIn("[NEGADO]", self.run_cmd("useradd x --password y"))
        self.assertIn("não está no grupo admin", self.run_cmd("sudo --password c123 useradd x --password y"))
        self.run_cmd("login --user ana --password a123")
        out = self.run_cmd("sudo --password a123 useradd zeca --password z1")
        self.assertIn("MODO_KERNEL", out)
        self.assertIn("zeca", self.k.accounts.users)
        self.assertEqual(self.sh.session.name, "ana")  # voltou ao modo usuário

    def test_wrong_password_is_rejected_and_logged(self):
        self.assertIn("Falha na autenticação", self.run_cmd("login --user carlos --password errada"))
        self.assertEqual(self.sh.session.name, "root")
        self.assertIn("FALHA de login para 'carlos'", self.k.fs.read(LOG_PATH).decode())

    def test_exec_requires_x_and_blocks_malware(self):
        self.run_cmd('create /home/carlos/s.sh -e --content "mkdir /home/carlos/feito"')
        self.run_cmd("chown carlos /home/carlos/s.sh")
        self.run_cmd("login --user carlos --password c123")
        self.assertIn("[NEGADO]", self.run_cmd("exec /home/carlos/s.sh"))  # 644: sem x
        self.run_cmd("chmod 755 /home/carlos/s.sh")
        self.run_cmd("exec /home/carlos/s.sh")
        self.assertTrue(self.k.fs.exists("/home/carlos/feito"))
        self.run_cmd('write /home/carlos/s.sh "@@REPLICAR@@"')
        self.assertIn("[BLOQUEADO]", self.run_cmd("exec /home/carlos/s.sh"))


if __name__ == "__main__":
    unittest.main()
