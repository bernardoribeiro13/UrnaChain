"""Protocolo da eleição: transações, regras, estado, fases, commit-reveal e apuração.

TUDO aqui é determinístico: dado o mesmo estado e a mesma lista de transações, todos os nós
chegam ao mesmo resultado. Por isso não há relógio nem sorteio neste arquivo. O "tempo" da
eleição é medido em altura de bloco.
"""
import re

from .crypto import canonico, endereco, sha256_hex, verify

TIPOS = ("cadastrar_eleitor", "criar_eleicao", "votar", "revelar")
CAMPOS_TX = {"type", "from", "pubkey", "nonce", "ts", "data", "id", "sig"}
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX128 = re.compile(r"[0-9a-f]{128}")
ESCOLHA = re.compile(r"[0-9]{2}|BR")
NUMERO = re.compile(r"[0-9]{2}")
LIMITE_INT = 2**53  # maior inteiro que o JavaScript do painel representa sem erro


class TxInvalida(Exception):
    """A transação viola alguma regra. A mensagem é mostrada no painel."""


class TxPrematura(TxInvalida):
    """Ainda não vale, mas pode valer em breve (falta chegar algo antes dela).

    Na mempool ela espera; dentro de um bloco é inválida como qualquer outra.
    """


class NonceFuturo(TxPrematura):
    """O nonce é maior que o esperado: falta uma transação anterior da mesma conta."""


def _exigir(condicao, motivo):
    if not condicao:
        raise TxInvalida(motivo)


def _inteiro(v):
    return type(v) is int and 0 <= v < LIMITE_INT


def _texto(v, maximo):
    if not (isinstance(v, str) and 1 <= len(v) <= maximo and v == v.strip()):
        return False
    # Faixa fixa em vez de isprintable(): a tabela Unicode muda entre versões do Python,
    # e dois nós com versões diferentes poderiam discordar.
    return all(ord(c) >= 32 and ord(c) != 127 and not 0xD800 <= ord(c) <= 0xDFFF for c in v)


def _casa(regex, v):
    return isinstance(v, str) and regex.fullmatch(v) is not None


# ---------------------------------------------------------------- transações

def calcular_id(tx: dict) -> str:
    return sha256_hex(canonico({k: v for k, v in tx.items() if k not in ("id", "sig")}))


def criar_tx(carteira, tipo, data, nonce, ts):
    tx = {
        "type": tipo, "from": carteira.endereco, "pubkey": carteira.pubkey,
        "nonce": nonce, "ts": int(ts), "data": data,
    }
    tx["id"] = calcular_id(tx)
    tx["sig"] = carteira.sign(tx["id"])
    return tx


def calcular_compromisso(eleicao_id, escolha, segredo, end):
    """Commit: esconde a escolha e amarra o voto ao endereço (não dá para copiar o de outro)."""
    return sha256_hex(f"{eleicao_id}|{escolha}|{segredo}|{end}")


def verificar_formato(tx):
    """Checagens que não dependem do estado: formato, id, endereço e assinatura."""
    _exigir(isinstance(tx, dict) and set(tx) == CAMPOS_TX, "formato de transação inválido")
    _exigir(isinstance(tx["type"], str) and tx["type"] in TIPOS, "tipo de transação desconhecido")
    _exigir(_inteiro(tx["nonce"]) and _inteiro(tx["ts"]), "nonce ou ts inválido")
    _exigir(_casa(HEX64, tx["pubkey"]), "chave pública inválida")
    _exigir(_casa(HEX128, tx["sig"]), "assinatura em formato inválido")
    _exigir(isinstance(tx["data"], dict), "data inválida")
    _exigir(tx["from"] == endereco(tx["pubkey"]), "endereço não corresponde à chave pública")
    try:
        id_certo = calcular_id(tx)
    except (ValueError, TypeError, RecursionError):
        raise TxInvalida("conteúdo não serializável")
    _exigir(tx["id"] == id_certo, "id não confere com o conteúdo")
    _exigir(verify(tx["pubkey"], tx["id"], tx["sig"]), "assinatura inválida")


# -------------------------------------------------------------------- estado

class Estado:
    """Fotografia da aplicação depois de um bloco.

    `clonar` é barato: copia só os dicionários de cima. Uma eleição é copiada apenas quando
    vai ser alterada (cópia na escrita).
    """

    def __init__(self, genesis):
        self.genesis = genesis
        self.altura = 0
        self.eleitores = {
            e["endereco"]: {"nome": e["nome"], "matricula": e["matricula"], "pubkey": e["pubkey"]}
            for e in genesis.eleitores
        }
        self.nonces = {}
        self.eleicoes = {}

    def clonar(self):
        novo = Estado.__new__(Estado)
        novo.genesis = self.genesis
        novo.altura = self.altura
        novo.eleitores = dict(self.eleitores)
        novo.nonces = dict(self.nonces)
        novo.eleicoes = dict(self.eleicoes)
        return novo

    def hash(self):
        """Resumo do estado inteiro, útil para comparar nós."""
        return sha256_hex(canonico({
            "altura": self.altura, "eleitores": self.eleitores,
            "nonces": self.nonces, "eleicoes": self.eleicoes,
        }))

    def _eleicao_mutavel(self, eid):
        e = dict(self.eleicoes[eid])
        e["compromissos"] = dict(e["compromissos"])
        e["revelacoes"] = dict(e["revelacoes"])
        self.eleicoes[eid] = e
        return e

    def _buscar_eleicao(self, eid):
        _exigir(isinstance(eid, str), "eleição inválida")
        if eid not in self.eleicoes:
            raise TxPrematura("eleição inexistente")
        return self.eleicoes[eid]

    # ------------------------------------------------------------- aplicação

    def aplicar(self, tx, altura):
        """Aplica uma transação como parte do bloco de altura `altura`, ou lança TxInvalida.

        Toda a validação acontece antes da primeira mudança: uma falha não altera o estado.
        """
        verificar_formato(tx)
        quem, d = tx["from"], tx["data"]
        # Primeiro as regras da eleição (assim o motivo mostrado é o mais útil),
        # depois a ordem (nonce). Cada regra devolve a mudança, aplicada só no fim.
        efetivar = getattr(self, "_tx_" + tx["type"])(tx, quem, d, altura)
        esperado = self.nonces.get(quem, 0)
        if tx["nonce"] > esperado:
            raise NonceFuturo(f"nonce futuro: esperado {esperado}, veio {tx['nonce']}")
        _exigir(tx["nonce"] == esperado, "nonce já usado (transação repetida)")
        efetivar()
        self.nonces[quem] = esperado + 1

    def _tx_cadastrar_eleitor(self, tx, quem, d, altura):
        _exigir(quem in self.genesis.mesario_por_end, "só mesário pode cadastrar eleitor")
        _exigir(set(d) == {"pubkey", "nome", "matricula"}, "dados do cadastro inválidos")
        _exigir(_casa(HEX64, d["pubkey"]), "chave pública do eleitor inválida")
        _exigir(_texto(d["nome"], 40) and _texto(d["matricula"], 20), "nome ou matrícula inválidos")
        end = endereco(d["pubkey"])
        _exigir(end not in self.genesis.mesario_por_end, "mesário não pode ser eleitor")
        _exigir(end not in self.eleitores, "eleitor já cadastrado")
        _exigir(all(e["matricula"] != d["matricula"] for e in self.eleitores.values()),
                "matrícula já cadastrada")
        return lambda: self.eleitores.__setitem__(end, dict(d))

    def _tx_criar_eleicao(self, tx, quem, d, altura):
        _exigir(quem in self.eleitores, "só eleitor cadastrado pode criar eleição")
        _exigir(set(d) == {"titulo", "chapas"}, "dados da eleição inválidos")
        _exigir(_texto(d["titulo"], 80), "título inválido (1 a 80 caracteres)")
        chapas = d["chapas"]
        _exigir(isinstance(chapas, list) and len(chapas) == 2, "a eleição precisa de exatamente 2 chapas")
        for c in chapas:
            _exigir(isinstance(c, dict) and set(c) == {"nome", "numero"}, "chapa inválida")
            _exigir(_texto(c["nome"], 40), "nome de chapa inválido (1 a 40 caracteres)")
            _exigir(_casa(NUMERO, c["numero"]) and c["numero"] != "00",
                    'número de chapa deve ter 2 dígitos e não pode ser "00"')
        _exigir(chapas[0]["numero"] != chapas[1]["numero"], "as chapas precisam de números diferentes")
        p = self.genesis.params
        nova = {
            "titulo": d["titulo"],
            "chapas": [dict(c) for c in chapas],
            "criador": quem,
            "altura": altura,
            "fim_votacao": altura + p["votacao_blocos"],
            "fim_revelacao": altura + p["votacao_blocos"] + p["revelacao_blocos"],
            "compromissos": {},
            "revelacoes": {},
        }
        return lambda: self.eleicoes.__setitem__(tx["id"], nova)

    def _tx_votar(self, tx, quem, d, altura):
        _exigir(quem in self.eleitores, "só eleitor cadastrado pode votar")
        _exigir(set(d) == {"eleicao_id", "compromisso"}, "dados do voto inválidos")
        e = self._buscar_eleicao(d["eleicao_id"])
        _exigir(_casa(HEX64, d["compromisso"]), "compromisso inválido")
        if fase(e, altura) == "aguardando":
            raise TxPrematura("a eleição ainda não abriu (fora da fase de votação)")
        _exigir(fase(e, altura) == "votacao", "fora da fase de votação")
        _exigir(quem not in e["compromissos"], "voto duplo: este eleitor já votou nesta eleição")

        def efetivar():
            self._eleicao_mutavel(d["eleicao_id"])["compromissos"][quem] = {
                "hash": d["compromisso"], "tx": tx["id"]}
        return efetivar

    def _tx_revelar(self, tx, quem, d, altura):
        _exigir(set(d) == {"eleicao_id", "escolha", "segredo"}, "dados da revelação inválidos")
        e = self._buscar_eleicao(d["eleicao_id"])
        _exigir(_casa(ESCOLHA, d["escolha"]), "escolha inválida")
        _exigir(_casa(HEX64, d["segredo"]), "segredo inválido")
        _exigir(fase(e, altura) == "revelacao", "fora da fase de revelação")
        _exigir(quem in e["compromissos"], "só quem votou pode revelar")
        # O hash vem antes da checagem de repetição para que uma revelação adulterada
        # seja sempre recusada com o motivo mais informativo.
        certo = calcular_compromisso(d["eleicao_id"], d["escolha"], d["segredo"], quem)
        _exigir(certo == e["compromissos"][quem]["hash"],
                "a revelação não bate com o compromisso registrado")
        _exigir(quem not in e["revelacoes"], "voto já revelado")

        def efetivar():
            self._eleicao_mutavel(d["eleicao_id"])["revelacoes"][quem] = d["escolha"]
        return efetivar


# ----------------------------------------------------------- fases e apuração

def fase(eleicao, altura):
    """Fase em que está um bloco de altura `altura`.

    Votação: h+1 .. h+V. Revelação: h+V+1 .. h+V+R. Depois: encerrada.
    """
    if altura <= eleicao["altura"]:
        return "aguardando"
    if altura <= eleicao["fim_votacao"]:
        return "votacao"
    if altura <= eleicao["fim_revelacao"]:
        return "revelacao"
    return "encerrada"


def apurar(eleicao, altura_ponta):
    """Apuração calculada só a partir do estado. É final quando a revelação termina."""
    votos = {c["numero"]: 0 for c in eleicao["chapas"]}
    brancos = nulos = 0
    for escolha in eleicao["revelacoes"].values():
        if escolha == "BR":
            brancos += 1
        elif escolha in votos:
            votos[escolha] += 1
        else:
            nulos += 1
    final = altura_ponta >= eleicao["fim_revelacao"]
    a, b = (c["numero"] for c in eleicao["chapas"])
    vencedora = None if votos[a] == votos[b] else (a if votos[a] > votos[b] else b)
    return {
        "votos": votos, "brancos": brancos, "nulos": nulos,
        "nao_revelados": len(eleicao["compromissos"]) - len(eleicao["revelacoes"]),
        "total_votantes": len(eleicao["compromissos"]),
        "final": final, "vencedora": vencedora if final else None,
    }
