"""Armazenamento de blocos: árvore com forks, escolha da cadeia principal e cache de estados."""
import json
import os
from collections import OrderedDict

from . import consensus
from .consensus import BlocoInvalido
from .protocol import Estado

MAX_ESTADOS = 300


class Chain:
    def __init__(self, genesis, arquivo=None):
        self.genesis = genesis
        self.hash_genesis = genesis.hash
        raiz = {"height": 0, "prev": "0" * 64, "slot": -1, "ts": genesis.genesis_time * 1000,
                "proposer": "", "txs": [], "txroot": "", "sig": ""}
        self.blocos = {self.hash_genesis: raiz}      # hash -> bloco (todos os ramos)
        self.principal = [self.hash_genesis]         # índice = altura
        self.tx_altura = {}                          # id da tx -> altura na cadeia principal
        self.vistos = {}                             # (proposer, slot) -> {hash: bloco}
        self.equivocacoes = {}                       # (proposer, slot) -> [bloco1, bloco2]
        self._raiz_estado = Estado(genesis)
        self._estados = OrderedDict()
        self._arquivo = None
        if arquivo:
            self._abrir(arquivo)

    # ---------------------------------------------------------------- consultas

    @property
    def ponta(self):
        return self.principal[-1]

    @property
    def altura(self):
        return len(self.principal) - 1

    @property
    def estado(self):
        return self.estado_de(self.ponta)

    def bloco(self, altura):
        return self.blocos[self.principal[altura]]

    def na_principal(self, h):
        alt = self.blocos[h]["height"]
        return alt <= self.altura and self.principal[alt] == h

    def estado_de(self, h):
        """Estado após o bloco `h`. Se saiu do cache, reexecuta a partir do ancestral em cache."""
        caminho, atual = [], h
        while atual != self.hash_genesis and atual not in self._estados:
            caminho.append(atual)
            atual = self.blocos[atual]["prev"]
        estado = self._raiz_estado if atual == self.hash_genesis else self._estados[atual]
        for x in reversed(caminho):
            b = self.blocos[x]
            estado = consensus.validar_e_executar(
                self.genesis, b, self.blocos[b["prev"]], estado)
            self._guardar_estado(x, estado)
        return estado

    def _guardar_estado(self, h, estado):
        self._estados[h] = estado
        while len(self._estados) > MAX_ESTADOS:
            self._estados.popitem(last=False)

    # ----------------------------------------------------------------- inserção

    def anotar_assinado(self, b, h):
        """Registra um bloco assinado pelo líder certo. Devolve as provas se houver equivocação."""
        chave = (b["proposer"], b["slot"])
        grupo = self.vistos.setdefault(chave, {})
        if h in grupo or len(grupo) >= 2:
            return None
        grupo[h] = b
        if len(grupo) == 2:
            self.equivocacoes[chave] = list(grupo.values())
            return self.equivocacoes[chave]
        return None

    def adicionar(self, b, slot_atual, salvar=True):
        """Tenta inserir um bloco. Lança BlocoInvalido se violar o consenso.

        Retorna dict com `status` em: duplicado, orfao, estendeu, fork, reorg.
        """
        h = consensus.verificar_cabecalho(self.genesis, b, slot_atual)
        provas = self.anotar_assinado(b, h)
        res = {"hash": h, "provas": provas, "removidos": [], "novos": []}
        if h in self.blocos:
            return {**res, "status": "duplicado"}
        if b["prev"] not in self.blocos:
            return {**res, "status": "orfao"}
        pai = self.blocos[b["prev"]]
        try:
            estado = consensus.validar_e_executar(
                self.genesis, b, pai, self.estado_de(b["prev"]))
        except BlocoInvalido as e:
            e.provas = provas  # a equivocação vale mesmo que o bloco seja recusado
            raise
        self.blocos[h] = b
        self._guardar_estado(h, estado)
        if salvar and self._arquivo:
            self._arquivo.write(json.dumps(b, ensure_ascii=False) + "\n")
            self._arquivo.flush()

        # Escolha de fork: maior altura. Em empate, o menor hash.
        melhor = (-b["height"], h) < (-self.altura, self.ponta)
        if not melhor:
            return {**res, "status": "fork"}
        res["removidos"], res["novos"] = self._trocar_ponta(h)
        res["status"] = "reorg" if res["removidos"] else "estendeu"
        return res

    def _trocar_ponta(self, h):
        """Faz de `h` a ponta. Retorna (hashes removidos, hashes novos) da cadeia principal."""
        novos, atual = [], h
        while not self.na_principal(atual):
            novos.append(atual)
            atual = self.blocos[atual]["prev"]
        novos.reverse()
        corte = self.blocos[atual]["height"] + 1
        removidos = self.principal[corte:]
        for x in removidos:
            for tx in self.blocos[x]["txs"]:
                self.tx_altura.pop(tx["id"], None)
        self.principal[corte:] = novos
        for x in novos:
            for tx in self.blocos[x]["txs"]:
                self.tx_altura[tx["id"]] = self.blocos[x]["height"]
        return removidos, novos

    # -------------------------------------------------------------- persistência

    def _abrir(self, arquivo):
        """Recarrega os blocos salvos, revalidando todos, e passa a anexar os novos."""
        os.makedirs(os.path.dirname(os.path.abspath(arquivo)), exist_ok=True)
        bons = []
        if os.path.exists(arquivo):
            with open(arquivo, encoding="utf-8") as f:
                for linha in f:
                    try:
                        b = json.loads(linha)
                        if self.adicionar(b, b["slot"], salvar=False)["status"] != "orfao":
                            bons.append(b)
                    except (ValueError, KeyError, TypeError, BlocoInvalido):
                        continue  # linha cortada por queda de energia, por exemplo
        tmp = arquivo + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for b in bons:
                f.write(json.dumps(b, ensure_ascii=False) + "\n")
        os.replace(tmp, arquivo)
        self._arquivo = open(arquivo, "a", encoding="utf-8")

    def fechar(self):
        if self._arquivo:
            self._arquivo.close()
            self._arquivo = None
