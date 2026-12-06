import os
import tempfile
import unittest

from urnachain import consensus as c
from urnachain.chain import Chain
from urnachain.consensus import BlocoInvalido
from urnachain.crypto import Wallet
from urnachain.genesis import Genesis
from urnachain.protocol import criar_tx


class TestConsenso(unittest.TestCase):
    def setUp(self):
        self.m = [Wallet.nova() for _ in range(3)]
        self.e = Wallet.nova()
        self.g = Genesis({
            "genesis_time": 1000, "slot_s": 3,
            "mesarios": [{"nome": f"m{i}", "pubkey": w.pubkey} for i, w in enumerate(self.m)],
            "eleitores": [{"nome": "e", "matricula": "1", "pubkey": self.e.pubkey}]})
        self.ch = Chain(self.g)

    def bloco(self, slot, pai=None, txs=(), quem=None, dt=0):
        pai = pai or self.ch.ponta
        alt = self.ch.blocos[pai]["height"]
        w = quem or self.m[slot % 3]
        return c.montar_bloco(self.g, w, pai, alt, slot, list(txs), (1000 + slot * 3) * 1000 + dt)

    def add(self, b, atual=1000):
        return self.ch.adicionar(b, atual)

    def recusa(self, trecho, b, atual=1000):
        with self.assertRaises(BlocoInvalido) as x:
            self.add(b, atual)
        self.assertIn(trecho, str(x.exception))

    def test_rodizio(self):
        self.assertEqual([c.lider(self.g, s)["nome"] for s in range(4)], ["m0", "m1", "m2", "m0"])
        self.assertEqual(c.slot_em(self.g, 1008.9), 2)

    def test_fora_da_vez(self):
        self.recusa("fora da vez", self.bloco(1, quem=self.m[0]))

    def test_assinatura_forjada(self):
        b = self.bloco(1, quem=self.m[0])
        b["proposer"] = self.m[1].endereco
        b["sig"] = self.m[0].sign(c.hash_bloco(b))
        self.recusa("assinatura", b)

    def test_slot_repetido_e_futuro(self):
        self.add(self.bloco(3))
        self.recusa("slot não é maior", self.bloco(3, dt=1))
        self.recusa("slot não é maior", self.bloco(2))
        self.recusa("futuro", self.bloco(6), atual=4)
        self.add(self.bloco(5), atual=4)  # tolerância de 1 slot

    def test_adulteracao(self):
        b = self.bloco(0)
        b["txs"] = [{"x": 1}]
        self.recusa("txroot", b)
        b = self.bloco(0)
        b["extra"] = 1
        self.recusa("formato", b)
        self.recusa("transação inválida", self.bloco(0, txs=[{"x": 1}]))

    def test_orfao_e_duplicado(self):
        b = self.bloco(0)
        self.assertEqual(self.add(b)["status"], "estendeu")
        self.assertEqual(self.add(b)["status"], "duplicado")
        orfao = c.montar_bloco(self.g, self.m[1], "f" * 64, 1, 1, [], 0)
        self.assertEqual(self.add(orfao)["status"], "orfao")

    def test_fork_menor_hash_e_equivocacao(self):
        a, b = self.bloco(0), self.bloco(0, dt=1, pai=self.ch.ponta)
        self.add(a)
        r = self.add(b)
        self.assertEqual(len(r["provas"]), 2)
        esperado = min(c.hash_bloco(a), c.hash_bloco(b))
        self.assertEqual(self.ch.ponta, esperado)
        outra = Chain(self.g)  # ordem inversa, mesmo resultado
        outra.adicionar(b, 9)
        outra.adicionar(a, 9)
        self.assertEqual(outra.ponta, esperado)

    def test_reorg_para_mais_longa(self):
        gen = self.ch.ponta
        tx = criar_tx(self.e, "criar_eleicao", {"titulo": "t", "chapas": [
            {"nome": "A", "numero": "13"}, {"nome": "B", "numero": "45"}]}, 0, 1)
        self.add(self.bloco(0, txs=[tx]))
        velho = self.ch.ponta
        self.assertIn(tx["id"], self.ch.tx_altura)
        b1 = self.bloco(1, pai=gen)
        self.add(b1)
        self.add(self.bloco(2, pai=c.hash_bloco(b1)))
        self.assertNotIn(velho, self.ch.principal)
        self.assertEqual(self.ch.altura, 2)
        self.assertNotIn(tx["id"], self.ch.tx_altura)
        self.assertEqual(self.ch.estado.eleicoes, {})

    def test_persistencia_e_cache(self):
        with tempfile.TemporaryDirectory() as d:
            arq = os.path.join(d, "x", "c.jsonl")
            self.ch = Chain(self.g, arq)
            for s in range(10):
                self.add(self.bloco(s))
            ponta, est = self.ch.ponta, self.ch.estado.hash()
            self.ch.fechar()
            with open(arq, "a") as f:
                f.write('{"cortado":')
            nova = Chain(self.g, arq)
            self.assertEqual(nova.ponta, ponta)
            nova._estados.clear()
            self.assertEqual(nova.estado.hash(), est)
            nova.fechar()


if __name__ == "__main__":
    unittest.main()
