import unittest

from urnachain.crypto import Wallet
from urnachain.genesis import Genesis
from urnachain.protocol import (Estado, NonceFuturo, TxInvalida, apurar,
                                calcular_compromisso, criar_tx, fase)

SEG = "ab" * 32


class TestProtocolo(unittest.TestCase):
    def setUp(self):
        self.mes = Wallet.nova()
        self.el = [Wallet.nova() for _ in range(4)]
        self.g = Genesis({
            "genesis_time": 1000, "slot_s": 3,
            "mesarios": [{"nome": "m1", "pubkey": self.mes.pubkey}],
            "eleitores": [{"nome": f"e{i}", "matricula": str(i), "pubkey": w.pubkey}
                          for i, w in enumerate(self.el)],
            "params": {"votacao_blocos": 5, "revelacao_blocos": 3},
        })
        self.s = Estado(self.g)

    def tx(self, w, tipo, data, nonce=None):
        n = self.s.nonces.get(w.endereco, 0) if nonce is None else nonce
        return criar_tx(w, tipo, data, n, 1)

    def ap(self, w, tipo, data, altura, nonce=None):
        tx = self.tx(w, tipo, data, nonce)
        self.s.aplicar(tx, altura)
        return tx

    def rejeita(self, trecho, *args, **kw):
        antes = self.s.hash()
        with self.assertRaises(TxInvalida) as c:
            self.ap(*args, **kw)
        self.assertIn(trecho, str(c.exception))
        self.assertEqual(antes, self.s.hash())  # a falha não pode mexer no estado

    def eleicao(self, altura=1):
        return self.ap(self.el[0], "criar_eleicao", {"titulo": "CA", "chapas": [
            {"nome": "Byte", "numero": "13"}, {"nome": "Kernel", "numero": "45"}]}, altura)["id"]

    def votar(self, i, eid, escolha, altura=2):
        w = self.el[i]
        return self.ap(w, "votar", {"eleicao_id": eid, "compromisso":
                       calcular_compromisso(eid, escolha, SEG, w.endereco)}, altura)

    def rev(self, eid, escolha):
        return {"eleicao_id": eid, "escolha": escolha, "segredo": SEG}

    def test_fases(self):
        e = self.s.eleicoes[self.eleicao(10)]
        self.assertEqual([fase(e, h) for h in (10, 11, 15, 16, 18, 19)],
                         ["aguardando", "votacao", "votacao", "revelacao", "revelacao", "encerrada"])

    def test_voto_duplo(self):
        eid = self.eleicao()
        self.votar(0, eid, "13")
        self.rejeita("voto duplo", self.el[0], "votar", {"eleicao_id": eid, "compromisso": "0" * 64}, 3)

    def test_fora_da_fase(self):
        eid = self.eleicao()
        voto = {"eleicao_id": eid, "compromisso": "0" * 64}
        self.rejeita("fora da fase de votação", self.el[0], "votar", voto, 7)
        self.rejeita("fora da fase de votação", self.el[0], "votar", voto, 1)
        self.votar(0, eid, "13")
        self.rejeita("fora da fase de revelação", self.el[0], "revelar", self.rev(eid, "13"), 6)
        self.rejeita("fora da fase de revelação", self.el[0], "revelar", self.rev(eid, "13"), 10)

    def test_revelacao_errada_e_repetida(self):
        eid = self.eleicao()
        self.votar(0, eid, "13")
        self.rejeita("não bate", self.el[0], "revelar", self.rev(eid, "45"), 7)
        self.rejeita("só quem votou", self.el[1], "revelar", self.rev(eid, "13"), 7)
        self.ap(self.el[0], "revelar", self.rev(eid, "13"), 7)
        self.rejeita("já revelado", self.el[0], "revelar", self.rev(eid, "13"), 8)

    def test_compromisso_copiado(self):
        eid = self.eleicao()
        original = self.votar(0, eid, "13")["data"]["compromisso"]
        self.ap(self.el[1], "votar", {"eleicao_id": eid, "compromisso": original}, 2)
        self.ap(self.el[0], "revelar", self.rev(eid, "13"), 7)
        # Mesmo conhecendo o segredo alheio, quem copiou não consegue revelar.
        self.rejeita("não bate", self.el[1], "revelar", self.rev(eid, "13"), 7)

    def test_apuracao(self):
        eid = self.eleicao()
        for i, v in enumerate(("13", "BR", "99", "45")):
            self.votar(i, eid, v)
        for i, v in enumerate(("13", "BR", "99")):
            self.ap(self.el[i], "revelar", self.rev(eid, v), 7)
        a = apurar(self.s.eleicoes[eid], 8)
        self.assertEqual((a["votos"], a["brancos"], a["nulos"], a["nao_revelados"], a["total_votantes"]),
                         ({"13": 1, "45": 0}, 1, 1, 1, 4))
        self.assertFalse(a["final"])
        a = apurar(self.s.eleicoes[eid], 9)
        self.assertTrue(a["final"])
        self.assertEqual(a["vencedora"], "13")

    def test_criar_eleicao_invalida(self):
        def d(a, b):
            return {"titulo": "x", "chapas": [{"nome": "A", "numero": a}, {"nome": "B", "numero": b}]}
        for a, b in (("13", "13"), ("00", "13"), ("1", "13"), ("١٢", "13"), (13, "14")):
            self.rejeita("", self.el[0], "criar_eleicao", d(a, b), 1)
        uma = d("13", "14")
        uma["chapas"].pop()
        self.rejeita("2 chapas", self.el[0], "criar_eleicao", uma, 1)
        self.rejeita("cadastrado", Wallet.nova(), "criar_eleicao", d("13", "14"), 1)

    def test_cadastro(self):
        novo = Wallet.nova()
        d = {"pubkey": novo.pubkey, "nome": "Novo", "matricula": "99"}
        self.rejeita("só mesário", self.el[0], "cadastrar_eleitor", d, 1)
        self.rejeita("matrícula", self.mes, "cadastrar_eleitor", {**d, "matricula": "1"}, 1)
        self.rejeita("mesário não pode", self.mes, "cadastrar_eleitor", {**d, "pubkey": self.mes.pubkey}, 1)
        self.ap(self.mes, "cadastrar_eleitor", d, 1)
        self.rejeita("já cadastrado", self.mes, "cadastrar_eleitor", {**d, "matricula": "98"}, 2)

    def test_nonce_e_assinatura(self):
        eid = self.eleicao()
        tx = self.votar(1, eid, "13")
        with self.assertRaises(TxInvalida):
            self.s.aplicar(tx, 3)
        with self.assertRaises(NonceFuturo):
            self.ap(self.el[2], "votar", {"eleicao_id": eid, "compromisso": "0" * 64}, 2, nonce=5)
        falsa = self.tx(self.el[2], "votar", {"eleicao_id": eid, "compromisso": "0" * 64})
        falsa["data"]["compromisso"] = "1" * 64
        for lixo in (falsa, None, [], {}, {**falsa, "type": ["votar"]}, {**falsa, "nonce": True}):
            with self.assertRaises(TxInvalida):
                self.s.aplicar(lixo, 2)

    def test_mesario_nao_vota(self):
        eid = self.eleicao()
        self.rejeita("só eleitor", self.mes, "votar", {"eleicao_id": eid, "compromisso": "0" * 64}, 2)


if __name__ == "__main__":
    unittest.main()
