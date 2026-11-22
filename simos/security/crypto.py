"""Criptografia do SimOS (só biblioteca padrão do Python).

Senhas: PBKDF2-HMAC-SHA256 com salt aleatório de 16 bytes e muitas iterações
(o custo alto torna ataques de força bruta caros). Formato guardado em /etc/shadow:

    $pbkdf2-sha256$<iterações>$<salt hex>$<hash hex>

Arquivos (criptografia em repouso): a chave é derivada da senha informada com
PBKDF2 (salt próprio de cada arquivo). O conteúdo é cifrado com uma cifra de fluxo
SHA-256 em modo contador (keystream = SHA-256(chave ‖ nonce ‖ contador)) e
autenticado com HMAC-SHA256 (encrypt-then-MAC), que detecta chave errada ou
qualquer alteração do texto cifrado. Formato gravado nos blocos:

    "SIMOSENC" | versão | iterações | salt(16) | nonce(16) | HMAC(32) | texto cifrado
"""

import hashlib
import hmac
import os
import struct

from ..fs.errors import FSError

PASSWORD_ITERATIONS = 100_000
FILE_KEY_ITERATIONS = 100_000

ENC_MAGIC = b"SIMOSENC"
ENC_VERSION = 1
_HEADER = struct.Struct("<8sBI16s16s32s")
HEADER_SIZE = _HEADER.size


class CryptoError(FSError):
    """Chave incorreta ou conteúdo cifrado adulterado."""


# ===================================================================== senhas
def hash_password(password: str, salt: bytes | None = None, iterations: int | None = None) -> str:
    salt = salt or os.urandom(16)
    iterations = iterations or PASSWORD_ITERATIONS
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"$pbkdf2-sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, scheme, iterations, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    if scheme != "pbkdf2-sha256":
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(iterations))
    return hmac.compare_digest(digest.hex(), digest_hex)  # comparação em tempo constante


# ===================================================================== arquivos
def _derive(key: str, salt: bytes, iterations: int) -> tuple[bytes, bytes]:
    material = hashlib.pbkdf2_hmac("sha256", key.encode(), salt, iterations, dklen=64)
    return material[:32], material[32:]  # chave de cifra, chave de autenticação


def stream_xor(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    """Cifra de fluxo: data XOR keystream, com keystream = SHA-256(chave ‖ nonce ‖ contador)."""
    if not data:
        return b""
    prefix = enc_key + nonce
    ks = b"".join(hashlib.sha256(prefix + struct.pack(">Q", i)).digest() for i in range(-(-len(data) // 32)))
    n = len(data)
    return (int.from_bytes(data, "little") ^ int.from_bytes(ks[:n], "little")).to_bytes(n, "little")


_keystream_xor = stream_xor


def is_encrypted_blob(data: bytes) -> bool:
    return data[:8] == ENC_MAGIC


def encrypt(plaintext: bytes, key: str, iterations: int | None = None) -> bytes:
    if not key:
        raise CryptoError("a chave de criptografia não pode ser vazia")
    iterations = iterations or FILE_KEY_ITERATIONS
    salt, nonce = os.urandom(16), os.urandom(16)
    enc_key, mac_key = _derive(key, salt, iterations)
    ciphertext = _keystream_xor(enc_key, nonce, plaintext)
    unsigned = _HEADER.pack(ENC_MAGIC, ENC_VERSION, iterations, salt, nonce, bytes(32))
    tag = hmac.new(mac_key, unsigned + ciphertext, hashlib.sha256).digest()
    return _HEADER.pack(ENC_MAGIC, ENC_VERSION, iterations, salt, nonce, tag) + ciphertext


def decrypt(blob: bytes, key: str) -> bytes:
    if not is_encrypted_blob(blob) or len(blob) < HEADER_SIZE:
        raise CryptoError("conteúdo não está no formato cifrado do SimOS")
    magic, version, iterations, salt, nonce, tag = _HEADER.unpack_from(blob, 0)
    if version != ENC_VERSION:
        raise CryptoError("versão de criptografia desconhecida")
    enc_key, mac_key = _derive(key, salt, iterations)
    ciphertext = blob[HEADER_SIZE:]
    unsigned = _HEADER.pack(magic, version, iterations, salt, nonce, bytes(32))
    expected = hmac.new(mac_key, unsigned + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise CryptoError("chave incorreta ou conteúdo cifrado adulterado (HMAC não confere)")
    return _keystream_xor(enc_key, nonce, ciphertext)
