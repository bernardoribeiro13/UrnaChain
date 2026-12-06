"""Consenso PoA no modelo Authority Round (Aura): slots, rodízio de líderes e validação."""
import re

from .crypto import canonico, sha256_hex, verify
from .protocol import TxInvalida

CAMPOS_BLOCO = {"height", "prev", "slot", "ts", "proposer", "txs", "txroot", "sig"}
CABECALHO = ("height", "prev", "slot", "ts", "proposer", "txroot")
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX128 = re.compile(r"[0-9a-f]{128}")
LIMITE_INT = 2**53


class BlocoInvalido(Exception):
    """O bloco viola alguma regra do consenso."""


def slot_em(genesis, agora):
    """Slot correspondente a um instante (segundos Unix)."""
    return int((agora - genesis.genesis_time) // genesis.slot_s)


def inicio_slot(genesis, slot):
    return genesis.genesis_time + slot * genesis.slot_s


def lider(genesis, slot):
    """Rodízio: cada slot tem um único mesário autorizado."""
    return genesis.mesarios[slot % len(genesis.mesarios)]


def calcular_txroot(txs):
    """Resumo das transações, incluindo as assinaturas."""
    return sha256_hex(canonico(txs))


def hash_bloco(bloco):
    return sha256_hex(canonico({c: bloco[c] for c in CABECALHO}))


def montar_bloco(genesis, carteira, pai_hash, pai_altura, slot, txs, ts):
    # O ts é mantido dentro do slot, como a regra de validação exige.
    ini = inicio_slot(genesis, slot) * 1000
    ts = min(max(int(ts), ini), ini + genesis.slot_s * 1000 - 1)
    b = {
        "height": pai_altura + 1, "prev": pai_hash, "slot": slot, "ts": ts,
        "proposer": carteira.endereco, "txs": txs, "txroot": calcular_txroot(txs),
    }
    b["sig"] = carteira.sign(hash_bloco(b))
    return b


def verificar_cabecalho(genesis, b, slot_atual):
    """Checagens que não dependem do pai. Retorna o hash do bloco."""
    if not isinstance(b, dict) or set(b) != CAMPOS_BLOCO or not isinstance(b["txs"], list):
        raise BlocoInvalido("formato de bloco inválido")
    for c in ("height", "slot", "ts"):
        if type(b[c]) is not int or not 0 <= b[c] < LIMITE_INT:
            raise BlocoInvalido(f"campo {c} inválido")
    for c, r in (("prev", HEX64), ("txroot", HEX64), ("sig", HEX128)):
        if not isinstance(b[c], str) or not r.fullmatch(b[c]):
            raise BlocoInvalido(f"campo {c} inválido")
    if b["slot"] > slot_atual + 1:
        raise BlocoInvalido("slot no futuro")
    ini = inicio_slot(genesis, b["slot"]) * 1000
    if not ini <= b["ts"] < ini + genesis.slot_s * 1000:
        raise BlocoInvalido("ts fora do intervalo do slot")
    dono = lider(genesis, b["slot"])
    if b["proposer"] != dono["endereco"]:
        raise BlocoInvalido(f"bloco fora da vez: o líder do slot {b['slot']} é {dono['nome']}")
    h = hash_bloco(b)
    if not verify(dono["pubkey"], h, b["sig"]):
        raise BlocoInvalido("assinatura do mesário inválida")
    return h


def validar_e_executar(genesis, b, pai, estado_pai):
    """Valida o bloco contra o pai (dict com height e slot) e devolve o novo estado."""
    if b["height"] != pai["height"] + 1:
        raise BlocoInvalido("altura não é a do pai + 1")
    if b["slot"] <= pai["slot"]:
        raise BlocoInvalido("slot não é maior que o do pai")
    if len(b["txs"]) > genesis.params["max_tx_bloco"]:
        raise BlocoInvalido("transações demais no bloco")
    try:
        raiz = calcular_txroot(b["txs"])
    except (ValueError, TypeError, RecursionError):
        raise BlocoInvalido("transações não serializáveis")
    if b["txroot"] != raiz:
        raise BlocoInvalido("txroot não confere com as transações")
    estado = estado_pai.clonar()
    for tx in b["txs"]:
        try:
            estado.aplicar(tx, b["height"])
        except TxInvalida as e:
            raise BlocoInvalido(f"transação inválida no bloco: {e}")
    estado.altura = b["height"]
    return estado
