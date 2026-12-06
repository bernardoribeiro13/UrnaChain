"""Primitivas criptográficas: JSON canônico, SHA-256 e assinaturas Ed25519."""
import hashlib
import json
import os
from functools import lru_cache

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


def canonico(obj) -> bytes:
    """Serializa sempre do mesmo jeito, para que todos os nós calculem o mesmo hash.

    Chaves ordenadas, sem espaços, UTF-8 e sem NaN/Infinity.
    """
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def sha256_hex(dados) -> str:
    if isinstance(dados, str):
        dados = dados.encode("utf-8")
    return hashlib.sha256(dados).hexdigest()


def endereco(pubkey_hex: str) -> str:
    """Endereço da conta = "U" + 39 primeiros dígitos do SHA-256 da chave pública."""
    return "U" + sha256_hex(bytes.fromhex(pubkey_hex))[:39]


@lru_cache(maxsize=20000)
def verify(pubkey_hex: str, mensagem: str, sig_hex: str) -> bool:
    """Confere uma assinatura. A função é pura, então o cache não afeta o determinismo."""
    try:
        chave = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pubkey_hex))
        chave.verify(bytes.fromhex(sig_hex), mensagem.encode("utf-8"))
        return True
    except (InvalidSignature, ValueError):
        return False


class Wallet:
    """Par de chaves de um participante."""

    def __init__(self, privada: Ed25519PrivateKey):
        self._privada = privada
        self.pubkey = privada.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        ).hex()
        self.endereco = endereco(self.pubkey)

    @classmethod
    def nova(cls):
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def load_or_create(cls, caminho):
        """Lê a chave do disco ou cria uma nova (32 bytes em hexadecimal)."""
        if os.path.exists(caminho):
            with open(caminho, encoding="ascii") as f:
                return cls(Ed25519PrivateKey.from_private_bytes(bytes.fromhex(f.read().strip())))
        os.makedirs(os.path.dirname(os.path.abspath(caminho)), exist_ok=True)
        carteira = cls.nova()
        bruta = carteira._privada.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        with open(caminho, "w", encoding="ascii") as f:
            f.write(bruta.hex())
        return carteira

    def sign(self, mensagem: str) -> str:
        return self._privada.sign(mensagem.encode("utf-8")).hex()
