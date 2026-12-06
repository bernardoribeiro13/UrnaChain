"""Eleitores-bot. Não têm privilégio nenhum: usam as mesmas rotas HTTP que o painel de um humano.

O sorteio aqui é livre porque acontece ANTES de a transação existir. Nada disso entra na
validação, então o consenso continua determinístico.
"""
import json
import random
import threading
import time
import urllib.error
import urllib.request

CHAPAS = [("Chapa Byte", "13"), ("Chapa Kernel", "45"), ("Chapa Ponteiro Nulo", "22"),
          ("Chapa Deadlock", "51"), ("Chapa Recursão", "77"), ("Chapa Segfault", "66"),
          ("Chapa Cache Quente", "32"), ("Chapa Tela Azul", "98")]
TITULOS = ["Eleição do CA de Computação", "Gestão do Centro Acadêmico", "Representação Discente",
           "Comissão da Semana de Computação", "Diretoria da Atlética"]
PERFIS = ["fiel_A", "fiel_B", "indeciso", "atrasado", "apressado"]
ESPERA_NOVA_ELEICAO = 8  # blocos de folga para dar tempo de ver o resultado

_abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Bot:
    def __init__(self, porta, perfil):
        self.base = f"http://127.0.0.1:{porta}"
        self.perfil = perfil
        self.momento = {}        # eleição -> quantos blocos restantes disparam o voto
        self.sem_eleicao_desde = None

    def _get(self, caminho):
        with _abridor.open(self.base + caminho, timeout=5) as r:
            return json.loads(r.read())

    def _post(self, caminho, corpo):
        req = urllib.request.Request(self.base + caminho, data=json.dumps(corpo).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with _abridor.open(req, timeout=5) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            return json.loads(e.read())

    def iniciar(self):
        threading.Thread(target=self._laco, daemon=True).start()

    def _laco(self):
        while True:
            time.sleep(1 + random.random())
            try:
                self.passo(self._get("/api/state"))
            except (OSError, ValueError, KeyError):
                pass

    def passo(self, s):
        # Vizinhos desligados: esperar a rede existir antes de agir.
        if s["no"]["pausado"] or not s["no"]["eleitor"] or s["altura"] == 0:
            return
        abertas = [e for e in s["eleicoes"] if e["fase"] != "encerrada"]
        for e in abertas:
            if e["fase"] == "votacao" and not e["meu_voto"]:
                if e["blocos_restantes"] <= self._quando(e, s):
                    self._post("/api/votar", {"eleicao_id": e["id"], "escolha": self._escolha(e)})
        self._talvez_criar(s, abertas)

    def _quando(self, e, s):
        """Vota quando restarem tantos blocos ou menos."""
        v = s["params"]["votacao_blocos"]
        if self.perfil == "apressado":
            return v
        if self.perfil == "atrasado":
            return max(3, v // 6)
        return self.momento.setdefault(e["id"], random.randint(max(3, v // 3), max(4, v - 2)))

    def _escolha(self, e):
        a, b = (c["numero"] for c in e["chapas"])
        if self.perfil == "fiel_A":
            return a
        if self.perfil == "fiel_B":
            return b
        if self.perfil == "indeciso":
            return random.choices([a, b, "BR", "00"], [35, 35, 15, 15])[0]
        return random.choice([a, b])

    def _talvez_criar(self, s, abertas):
        if abertas or s["eleicoes_pendentes"]:
            self.sem_eleicao_desde = None
            return
        if self.sem_eleicao_desde is None:
            self.sem_eleicao_desde = s["altura"]
        # Cada perfil espera um tempo diferente, para não criarem todos juntos.
        ordem = {"apressado": 0, "fiel_A": 1, "fiel_B": 2, "indeciso": 3, "atrasado": 4}[self.perfil]
        folga = (ESPERA_NOVA_ELEICAO if s["eleicoes"] else 2) + 4 * ordem
        if s["altura"] - self.sem_eleicao_desde < folga:
            return
        (na, a), (nb, b) = random.sample(CHAPAS, 2)
        self._post("/api/criar_eleicao", {
            "titulo": f"{random.choice(TITULOS)} nº {s['altura']}",
            "chapas": [{"nome": na, "numero": a}, {"nome": nb, "numero": b}]})
