"""Nó P2P: HTTP, gossip, mempool, produtor de blocos, heartbeat, sincronização e API do painel.

Regra de concorrência: todo acesso à cadeia, à mempool e aos vizinhos usa `self.trava`, e nunca
se fala com a rede segurando essa trava.
"""
import json
import os
import queue
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import consensus
from .chain import Chain
from .consensus import BlocoInvalido
from .crypto import Wallet, sha256_hex
from .genesis import slug
from .protocol import (TxInvalida, TxPrematura, apurar, calcular_compromisso, criar_tx,
                       fase, verificar_formato)
from .segredos import Segredos

TTL_TX = 120            # segundos que uma transação espera na mempool
MAX_MEMPOOL = 5000
HEARTBEAT_S = 2
FALHAS_PARA_CAIR = 3
REENVIO_S = 4           # reenvio das próprias transações ainda não confirmadas
MAX_CORPO = 4 * 1024 * 1024
MAX_VIZINHOS = 50
MAX_LACUNA = 60         # acima disso considera-se que a rede inteira estava desligada
CABECALHO_NO = "X-UrnaChain-No"
PAINEL = os.path.join(os.path.dirname(__file__), "static", "index.html")

# Ignora proxies do sistema: a conversa é sempre direta entre os nós.
_abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ErroUso(Exception):
    """Pedido inválido feito pelo painel."""


class Vizinho:
    def __init__(self, url, fixo):
        self.url = url
        self.fixo = fixo          # veio da linha de comando (não é descartado)
        self.id = None            # endereço da carteira do outro nó
        self.nome = url
        self.vivo = False
        self.ja_viveu = False
        self.caido = False
        self.falhas = 0
        self.tentativas = 0
        self.altura = None
        self.ponta = None
        self.rtt = None
        self.rede_diferente = False
        self.removido = False
        self.fila = queue.Queue(maxsize=1000)


class Node:
    def __init__(self, genesis, nome, porta, vizinhos, anuncio, pasta, role=None, host="127.0.0.1"):
        self.genesis = genesis
        self.nome = nome
        self.porta = porta
        self.host = host
        self.anuncio = anuncio
        self.pasta = pasta
        s = slug(nome)
        self.carteira = Wallet.load_or_create(os.path.join(pasta, "keys", s + ".key"))
        self.id = self.carteira.endereco
        self.mesario = self.id in genesis.mesario_por_end
        if role == "mesario" and not self.mesario:
            raise SystemExit(f"{nome} não está na lista de mesários do gênese.")
        self.role = "mesario" if self.mesario else (role or "eleitor")
        self.segredos = Segredos(os.path.join(pasta, "segredos", s + ".json"))
        self.trava = threading.RLock()
        self.chain = Chain(genesis, os.path.join(pasta, "chain", f"{s}-{genesis.hash[:12]}.jsonl"))

        self.pendentes = {}        # id -> {tx, chegada, propria, reenvio}
        self.ordem = []            # ids pendentes aplicáveis, na ordem de aplicação
        self.estado_pend = self.chain.estado.clonar()

        self.vizinhos = []
        self.eventos = deque(maxlen=300)
        self._n_evento = 0
        self._ja_emitido = set()
        self._fases = {}

        self.pausado = False
        self.latencia_ms = 0
        self.particao = set()      # ids bloqueados
        self.censurados = set()
        self.equivocar_armado = False
        self.ultimo_slot_produzido = -1
        self._ultimo_slot_checado = None
        self._livre_de_perda_ate = 0
        self.pronto = threading.Event()
        self._trava_sync = threading.Lock()

        self.gossip_enviadas = 0
        self.gossip_recebidas = 0
        self.reorgs = 0
        self._chegada_voto = {}    # id do voto -> instante em que este nó o conheceu
        self._lat_todos = deque(maxlen=200)
        self._lat_proprios = deque(maxlen=200)
        self._perdidos_cache = (None, None)

        for u in vizinhos:
            self._novo_vizinho(u, fixo=True)
        with self.trava:
            self._fases = self._calcular_fases()

    # ----------------------------------------------------------------- utilidades

    def evento(self, kind, msg, chave=None, dados=None):
        """Registra um evento. `chave` evita repetir o mesmo acontecimento."""
        with self.trava:
            if chave is not None:
                if chave in self._ja_emitido:
                    return
                self._ja_emitido.add(chave)
            self._n_evento += 1
            self.eventos.append({"n": self._n_evento, "ts": int(time.time() * 1000),
                                 "kind": kind, "msg": msg, "dados": dados})
        print(f"[{time.strftime('%H:%M:%S')}] [{self.nome}] {kind}: {msg}", flush=True)

    def slot_atual(self):
        return consensus.slot_em(self.genesis, time.time())

    def nome_de(self, end):
        return self.genesis.nome_de(end, self.chain.estado)

    def _http(self, url, corpo=None, timeout=3.0):
        """Chamada a outro nó, com a latência simulada aplicada no envio."""
        if self.latencia_ms:
            time.sleep(self.latencia_ms / 1000)
        dados = None if corpo is None else json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=dados, headers={
            "Content-Type": "application/json", CABECALHO_NO: self.id})
        try:
            with _abridor.open(req, timeout=timeout) as r:
                return json.loads(r.read(64 * 1024 * 1024))
        except urllib.error.HTTPError as e:
            e.close()
            raise OSError(f"HTTP {e.code}")
        except ValueError as e:
            raise OSError(f"resposta inválida: {e}")

    # ------------------------------------------------------------------- vizinhos

    def _novo_vizinho(self, url, fixo):
        with self.trava:
            url = url.rstrip("/")
            if len(self.vizinhos) >= MAX_VIZINHOS or any(v.url == url for v in self.vizinhos):
                return None
            v = Vizinho(url, fixo)
            self.vizinhos.append(v)
        return v

    def _iniciar_vizinho(self, v):
        threading.Thread(target=self._laco_envio, args=(v,), daemon=True).start()
        threading.Thread(target=self._laco_heartbeat, args=(v,), daemon=True).start()

    def _fala_com(self, v):
        return not (v.removido or v.rede_diferente or (v.id and v.id in self.particao))

    def registrar(self, corpo):
        """Outro nó se apresentou. Só entra se o endereço anunciado responder."""
        url, vid = corpo.get("url"), corpo.get("id")
        if not (isinstance(url, str) and url.startswith("http://") and len(url) < 200):
            raise ErroUso("url inválida")
        with self.trava:
            if vid == self.id or any(v.id == vid for v in self.vizinhos):
                return {"ok": True, "conhecido": True}

        def conferir():
            try:
                tip = self._http(url.rstrip("/") + "/api/tip")
            except OSError:
                return  # o endereço não é alcançável daqui (ex.: nome interno do Docker)
            with self.trava:
                if (not isinstance(tip, dict) or tip.get("rede") != self.genesis.hash
                        or tip.get("id") == self.id
                        or any(v.id == tip.get("id") for v in self.vizinhos)):
                    return
                v = self._novo_vizinho(url, fixo=False)
            if v:
                self._iniciar_vizinho(v)

        threading.Thread(target=conferir, daemon=True).start()
        return {"ok": True}

    def _laco_heartbeat(self, v):
        """Detector de falhas: 3 heartbeats sem resposta = vizinho suspeito de falha."""
        while not v.removido:
            if self.pausado or not self._fala_com(v):
                with self.trava:
                    v.vivo = False
                    v.tentativas += 1
                time.sleep(0.5)
                continue
            inicio = time.time()
            try:
                tip = self._http(v.url + "/api/tip")
                self._heartbeat_ok(v, tip, (time.time() - inicio) * 1000)
            except (OSError, KeyError, TypeError, AttributeError):
                self._heartbeat_falhou(v)
            time.sleep(HEARTBEAT_S)

    def _heartbeat_ok(self, v, tip, rtt):
        altura, ponta, vid = int(tip["altura"]), str(tip["ponta"]), str(tip["id"])
        with self.trava:
            v.tentativas += 1
            if vid == self.id or any(o is not v and o.id == vid and not o.removido
                                     for o in self.vizinhos):
                v.removido = True   # sou eu mesmo, ou um nó que já conheço por outro endereço
                self.vizinhos.remove(v)
                return
            v.rede_diferente = tip["rede"] != self.genesis.hash
            if v.rede_diferente:
                self.evento("bloco_rejeitado", f"{v.url} usa outro gênese e foi ignorado",
                            ("rede", v.url))
                v.vivo = False
                return
            primeira, voltou = not v.ja_viveu, v.caido
            v.id, v.nome = vid, str(tip["nome"])[:40]
            v.vivo, v.ja_viveu, v.caido, v.falhas = True, True, False, 0
            v.altura, v.ponta, v.rtt = altura, ponta, round(rtt)
            atras = altura > self.chain.altura or (
                altura == self.chain.altura and ponta not in self.chain.blocos)
        if voltou:
            self.evento("vizinho_voltou", f"{v.nome} voltou a responder")
        if primeira or voltou:
            try:
                self._http(v.url + "/api/peers/register",
                           {"url": self.anuncio, "id": self.id, "nome": self.nome})
            except OSError:
                pass
        if atras:
            self.sincronizar(v)

    def _heartbeat_falhou(self, v):
        with self.trava:
            v.tentativas += 1
            v.falhas += 1
            caiu = v.falhas >= FALHAS_PARA_CAIR and not v.caido and v.ja_viveu
            if v.falhas >= FALHAS_PARA_CAIR:
                v.vivo = False
                v.caido = v.caido or v.ja_viveu
        if caiu:
            self.evento("vizinho_caiu", f"{v.nome} não respondeu a {FALHAS_PARA_CAIR} heartbeats")

    # --------------------------------------------------------------------- gossip

    def _laco_envio(self, v):
        """Envia a fila do vizinho, respeitando o instante de entrega de cada mensagem."""
        while not v.removido:
            try:
                quando, caminho, corpo = v.fila.get(timeout=1)
            except queue.Empty:
                continue
            espera = quando - time.time()
            if espera > 0:
                time.sleep(espera)
            if self.pausado or not self._fala_com(v):
                continue
            try:
                dados = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
                req = urllib.request.Request(v.url + caminho, data=dados, headers={
                    "Content-Type": "application/json", CABECALHO_NO: self.id})
                with _abridor.open(req, timeout=3) as r:
                    r.read()
                with self.trava:
                    self.gossip_enviadas += 1
            except OSError:
                pass  # o heartbeat cuida da detecção e o sync recupera o que faltou

    def _enfileirar(self, v, caminho, corpo):
        try:
            v.fila.put_nowait((time.time() + self.latencia_ms / 1000, caminho, corpo))
        except queue.Full:
            pass

    def espalhar(self, caminho, corpo, exceto=None):
        if self.pausado:
            return
        with self.trava:
            alvos = [v for v in self.vizinhos if v.vivo and v.id != exceto and self._fala_com(v)]
        for v in alvos:
            self._enfileirar(v, caminho, corpo)

    # -------------------------------------------------------------------- mempool

    def _reconstruir_mempool(self):
        """Revalida as pendentes sobre a ponta atual. Chamar com a trava."""
        estado = self.chain.estado.clonar()
        prox = self.chain.altura + 1
        self.ordem = []
        faltam = [p for p in self.pendentes.values()]
        motivos = {}
        progresso = True
        while progresso:   # repete porque uma transação pode depender de outra
            progresso, resto = False, []
            for p in faltam:
                try:
                    estado.aplicar(p["tx"], prox)
                    self.ordem.append(p["tx"]["id"])
                    progresso = True
                except TxPrematura:
                    resto.append(p)
                except TxInvalida as e:
                    motivos[p["tx"]["id"]] = str(e)
            faltam = resto
        for i, motivo in motivos.items():
            p = self.pendentes.pop(i)
            if i not in self.chain.tx_altura and "nonce já usado" not in motivo:
                self.evento("tx_rejeitada",
                            f"{p['tx']['type']} de {self.nome_de(p['tx']['from'])} saiu da mempool: {motivo}",
                            ("txr", i))
        self.estado_pend = estado

    def receber_tx(self, tx, origem=None, propria=False):
        """Valida e guarda uma transação. Retorna (ok, mensagem)."""
        with self.trava:
            try:
                verificar_formato(tx)
                if tx["id"] in self.chain.tx_altura or tx["id"] in self.pendentes:
                    return True, "já conhecida"
                if len(self.pendentes) >= MAX_MEMPOOL:
                    raise TxInvalida("mempool cheia")
                espera = False
                try:
                    self.estado_pend.aplicar(tx, self.chain.altura + 1)
                except TxPrematura:
                    if propria:
                        raise
                    if tx["nonce"] > self.estado_pend.nonces.get(tx["from"], 0) + 20:
                        raise
                    if sum(
                            p["tx"]["from"] == tx["from"] for p in self.pendentes.values()) >= 20:
                        raise
                    espera = True
            except TxInvalida as e:
                tid = tx.get("id") if isinstance(tx, dict) else None
                if isinstance(tid, str):
                    self.evento("tx_rejeitada",
                                f"{tx.get('type')} de {self._nome_seguro(tx.get('from'))} recusada: {e}",
                                ("txr", tid))
                return False, str(e)
            agora = time.time()
            self.pendentes[tx["id"]] = {"tx": tx, "chegada": agora, "propria": propria,
                                        "reenvio": agora}
            if not espera:
                self.ordem.append(tx["id"])
            if tx["type"] == "votar":
                self._chegada_voto.setdefault(tx["id"], agora)
            self.evento("tx_recebida",
                        f"{tx['type']} de {self.nome_de(tx['from'])} entrou na mempool",
                        ("tx", tx["id"]))
            censurada = tx["from"] in self.censurados
        if not censurada:
            self.espalhar("/api/tx", tx, exceto=origem)
        return True, "em espera" if espera else "aceita"

    def _nome_seguro(self, end):
        return self.nome_de(end) if isinstance(end, str) else "?"

    # --------------------------------------------------------------------- blocos

    def receber_bloco(self, b, origem=None, em_sync=False, proprio=False):
        """Valida e insere um bloco. Retorna (status, motivo)."""
        with self.trava:
            try:
                res = self.chain.adicionar(b, self.slot_atual())
            except BlocoInvalido as e:
                self._avisar_equivocacao(getattr(e, "provas", None))
                quem = b.get("proposer") if isinstance(b, dict) else None
                chave = b.get("sig") if isinstance(b, dict) else None
                self.evento("bloco_rejeitado",
                            f"Bloco de {self._nome_seguro(quem)} recusado: {e}",
                            ("blr", chave) if isinstance(chave, str) else None)
                return "invalido", str(e)
            self._avisar_equivocacao(res["provas"])
            status = res["status"]
            if status in ("estendeu", "fork", "reorg"):
                self._apos_bloco(b, res, em_sync, proprio)
        if status in ("estendeu", "fork", "reorg") and not em_sync and not proprio:
            self.espalhar("/api/block", b, exceto=origem)
        if status == "orfao" and not em_sync:
            with self.trava:
                v = next((x for x in self.vizinhos if x.id == origem), None)
            if v:
                threading.Thread(target=self.sincronizar, args=(v,), daemon=True).start()
        return status, ""

    def _avisar_equivocacao(self, provas):
        if not provas:
            return
        a = provas[0]
        hs = [consensus.hash_bloco(p) for p in provas]
        self.evento("equivocacao",
                    f"{self.nome_de(a['proposer'])} assinou dois blocos no slot {a['slot']}: "
                    f"{hs[0][:10]}… e {hs[1][:10]}…",
                    ("eq", a["proposer"], a["slot"]),
                    {"provas": [{"hash": h, "sig": p["sig"], "slot": p["slot"], "ts": p["ts"],
                                 "height": p["height"]} for h, p in zip(hs, provas)]})

    def _apos_bloco(self, b, res, em_sync, proprio):
        """Efeitos de um bloco novo: eventos, métricas e mempool. Chamar com a trava."""
        quem = self.nome_de(b["proposer"])
        if proprio:
            self.evento("bloco_produzido",
                        f"Produzi o bloco #{b['height']} no slot {b['slot']} ({len(b['txs'])} tx)")
        elif not em_sync:
            self.evento("bloco_recebido",
                        f"Bloco #{b['height']} de {quem} no slot {b['slot']} ({len(b['txs'])} tx)")
        if res["status"] == "fork":
            if not em_sync:
                self.evento("fork", f"Ramo paralelo na altura {b['height']}, bloco de {quem}")
            return
        if res["status"] == "reorg":
            self.reorgs += 1
            self.evento("reorg", f"Troquei {len(res['removidos'])} bloco(s) pelo ramo vencedor, "
                                 f"que tem {len(res['novos'])}. Nova altura: {self.chain.altura}")
        agora = time.time()
        # Transações dos blocos abandonados voltam para a mempool.
        for h in res["removidos"]:
            for tx in self.chain.blocos[h]["txs"]:
                if tx["id"] not in self.chain.tx_altura:
                    self.pendentes.setdefault(tx["id"], {
                        "tx": tx, "chegada": agora, "propria": tx["from"] == self.id,
                        "reenvio": 0})
        for h in res["novos"]:
            bloco = self.chain.blocos[h]
            for tx in bloco["txs"]:
                self.pendentes.pop(tx["id"], None)
                self._evento_tx(tx, bloco["height"])
                t0 = self._chegada_voto.pop(tx["id"], None)
                if t0 is not None and not em_sync:
                    self._lat_todos.append(agora - t0)
                    if tx["from"] == self.id:
                        self._lat_proprios.append(agora - t0)
        self._reconstruir_mempool()
        self._eventos_de_fase()

    def _evento_tx(self, tx, altura):
        est = self.chain.estado
        nome, d = self.nome_de(tx["from"]), tx["data"]
        titulo = est.eleicoes.get(d.get("eleicao_id"), {}).get("titulo", "?")
        kind, msg = {
            "votar": ("voto_registrado", f'{nome} votou em "{titulo}" (bloco #{altura})'),
            "revelar": ("revelacao", f'{nome} revelou o voto de "{titulo}" (bloco #{altura})'),
            "criar_eleicao": ("eleicao_criada",
                              f'{nome} criou a eleição "{d.get("titulo")}" (bloco #{altura})'),
            "cadastrar_eleitor": ("tx_recebida", f"{d.get('nome')} foi cadastrado por {nome}"),
        }[tx["type"]]
        self.evento(kind, msg, ("cad", tx["id"]))

    def _calcular_fases(self):
        prox = self.chain.altura + 1
        return {i: fase(e, prox) for i, e in self.chain.estado.eleicoes.items()}

    def _eventos_de_fase(self):
        novas = self._calcular_fases()
        est = self.chain.estado
        nomes = {"votacao": "votação", "revelacao": "revelação", "encerrada": "encerrada"}
        for i, f in novas.items():
            if self._fases.get(i) == f or f == "aguardando":
                continue
            e = est.eleicoes[i]
            self.evento("fase_mudou", f'"{e["titulo"]}" entrou na fase: {nomes[f]}', ("fase", i, f))
            if f == "encerrada":
                a = apurar(e, self.chain.altura)
                placar = ", ".join(f'{c["nome"]} {a["votos"][c["numero"]]}' for c in e["chapas"])
                self.evento("apuracao_final",
                            f'"{e["titulo"]}": {placar}, brancos {a["brancos"]}, nulos {a["nulos"]}, '
                            f'não revelados {a["nao_revelados"]}', ("fim", i))
        self._fases = novas

    # -------------------------------------------------------------- sincronização

    def sincronizar(self, v):
        """Acha o último bloco em comum com o vizinho e baixa o que falta."""
        if not self._trava_sync.acquire(blocking=False):
            return
        try:
            with self.trava:
                de = max(0, self.chain.altura - 30)
            while True:
                r = self._http(f"{v.url}/api/hashes?from={de}", timeout=10)
                hashes = r["hashes"]
                with self.trava:
                    comum = next((de + i for i in range(len(hashes) - 1, -1, -1)
                                  if hashes[i] in self.chain.blocos), None)
                if comum is not None or de == 0:
                    break
                de = max(0, de - 500)
            if comum is None:
                return
            baixados, prox = 0, comum + 1
            while not self.pausado and self._fala_com(v):
                blocos = self._http(f"{v.url}/api/chain?from={prox}", timeout=15)["blocos"]
                if not blocos:
                    break
                for b in blocos:
                    status, _ = self.receber_bloco(b, em_sync=True)
                    if status in ("invalido", "orfao"):
                        return
                    baixados += status != "duplicado"
                prox += len(blocos)
            if baixados:
                self.evento("sync", f"Sincronizei {baixados} bloco(s) com {v.nome}, "
                                    f"a partir da altura {comum}")
        except (OSError, KeyError, TypeError):
            pass
        finally:
            self._trava_sync.release()

    # ------------------------------------------------------------------- produtor

    def _laco_produtor(self):
        self.pronto.wait()
        while True:
            agora = time.time()
            slot = consensus.slot_em(self.genesis, agora)
            time.sleep(max(0.01, consensus.inicio_slot(self.genesis, slot + 1) - agora + 0.02))
            try:
                self._produzir(self.slot_atual())
            except Exception as e:  # o produtor nunca pode morrer em silêncio
                print(f"[{self.nome}] erro no produtor: {e!r}", file=sys.stderr, flush=True)

    def _escolher_txs(self):
        estado, prox, txs = self.chain.estado.clonar(), self.chain.altura + 1, []
        for i in self.ordem:
            p = self.pendentes.get(i)
            if not p or p["tx"]["from"] in self.censurados:
                continue
            try:
                estado.aplicar(p["tx"], prox)
                txs.append(p["tx"])
            except TxInvalida:
                continue
            if len(txs) >= self.genesis.params["max_tx_bloco"]:
                break
        return txs

    def _produzir(self, slot):
        if self.pausado or not self.pronto.is_set() or self._trava_sync.locked():
            return
        with self.trava:
            if (slot < 0 or consensus.lider(self.genesis, slot)["endereco"] != self.id
                    or slot <= self.ultimo_slot_produzido
                    or (self.id, slot) in self.chain.vistos
                    or self.chain.bloco(self.chain.altura)["slot"] >= slot):
                return
            self.ultimo_slot_produzido = slot
            ponta, altura, txs = self.chain.ponta, self.chain.altura, self._escolher_txs()
            agora = int(time.time() * 1000)
            b = consensus.montar_bloco(self.genesis, self.carteira, ponta, altura, slot, txs, agora)
            gemeo = None
            if self.equivocar_armado:
                self.equivocar_armado = False
                # Muda só o horário: já basta para ser outro bloco, com outro hash.
                outro_ts = b["ts"] - 1 if b["ts"] > consensus.inicio_slot(self.genesis, slot) * 1000 \
                    else b["ts"] + 1
                gemeo = consensus.montar_bloco(
                    self.genesis, self.carteira, ponta, altura, slot, txs, outro_ts)
            vivos = [v for v in self.vizinhos if v.vivo and self._fala_com(v)]
            self.receber_bloco(b, proprio=True)
        if gemeo is None:
            self.espalhar("/api/block", b)
            return
        for i, v in enumerate(vivos):
            self._enfileirar(v, "/api/block", b if i % 2 == 0 else gemeo)
        self.evento("equivocacao", f"DEMONSTRAÇÃO: assinei dois blocos no slot {slot} e mandei um "
                                   "para cada metade dos vizinhos")

    # ------------------------------------------------------------ tarefas de fundo

    def _laco_tarefas(self):
        while True:
            time.sleep(0.5)
            if self.pausado:
                continue
            try:
                self._checar_slot_perdido()
                self._limpar_e_reenviar()
                self._revelar_automatico()
            except Exception as e:
                print(f"[{self.nome}] erro nas tarefas: {e!r}", file=sys.stderr, flush=True)

    def _checar_slot_perdido(self):
        alvo = self.slot_atual() - 2    # dá tempo de um bloco atrasado chegar
        if alvo == self._ultimo_slot_checado or not self.pronto.is_set():
            return
        self._ultimo_slot_checado = alvo
        with self.trava:
            if time.time() < self._livre_de_perda_ate or self.chain.altura == 0:
                return
            alt = self.chain.altura
            while alt > 0 and self.chain.bloco(alt)["slot"] > alvo:
                alt -= 1
            if alt > 0 and self.chain.bloco(alt)["slot"] < alvo:
                dono = consensus.lider(self.genesis, alvo)["nome"]
                self.evento("slot_perdido", f"Slot {alvo} ficou vazio: era a vez de {dono}",
                            ("slot", alvo))

    def _limpar_e_reenviar(self):
        agora, reenviar = time.time(), []
        with self.trava:
            velhas = [i for i, p in self.pendentes.items() if agora - p["chegada"] > TTL_TX]
            for i in velhas:
                p = self.pendentes.pop(i)
                self._chegada_voto.pop(i, None)
                self.evento("tx_rejeitada", f"{p['tx']['type']} de {self.nome_de(p['tx']['from'])} "
                                            f"expirou na mempool ({TTL_TX} s)")
            if velhas:
                self._reconstruir_mempool()
            for p in self.pendentes.values():
                if p["propria"] and agora - p["reenvio"] > REENVIO_S:
                    p["reenvio"] = agora
                    reenviar.append(p["tx"])
        for tx in reenviar:
            self.espalhar("/api/tx", tx)

    def _revelar_automatico(self):
        with self.trava:
            est, prox, fazer = self.chain.estado, self.chain.altura + 1, []
            for eid, e in est.eleicoes.items():
                meu = e["compromissos"].get(self.id)
                if not meu or self.id in e["revelacoes"] or fase(e, prox) != "revelacao":
                    continue
                if any(p["tx"]["type"] == "revelar" and p["tx"]["from"] == self.id
                       and p["tx"]["data"].get("eleicao_id") == eid for p in self.pendentes.values()):
                    continue
                s = self.segredos.obter(eid, meu["hash"])
                if s:
                    fazer.append({"eleicao_id": eid, **s})
        for d in fazer:
            try:
                self.enviar_tx("revelar", d)
            except ErroUso:
                pass

    # ------------------------------------------------------------------- carteira

    def _proximo_nonce(self):
        n = self.estado_pend.nonces.get(self.id, 0)
        meus = [p["tx"]["nonce"] + 1 for p in self.pendentes.values() if p["tx"]["from"] == self.id]
        return max([n] + meus)

    def _montar_tx(self, tipo, data):
        return criar_tx(self.carteira, tipo, data, self._proximo_nonce(), time.time() * 1000)

    def enviar_tx(self, tipo, data):
        with self.trava:
            tx = self._montar_tx(tipo, data)
            ok, msg = self.receber_tx(tx, propria=True)
        if not ok:
            raise ErroUso(msg)
        return tx

    def votar(self, eleicao_id, escolha):
        if not (isinstance(escolha, str) and isinstance(eleicao_id, str)):
            raise ErroUso("informe eleicao_id e escolha como texto")
        if escolha != "BR" and not (len(escolha) == 2 and escolha.isascii() and escolha.isdigit()):
            raise ErroUso('a escolha deve ter 2 dígitos ou ser "BR"')
        segredo = secrets.token_hex(32)
        comp = calcular_compromisso(eleicao_id, escolha, segredo, self.id)
        with self.trava:
            e = self.estado_pend.eleicoes.get(eleicao_id)
            if e and self.id in e["compromissos"]:
                raise ErroUso("voto duplo: este eleitor já votou nesta eleição")
            # Primeiro salva o segredo: sem ele o voto nunca poderia ser revelado.
            self.segredos.guardar(eleicao_id, comp, escolha, segredo)
            tx = self.enviar_tx("votar", {"eleicao_id": eleicao_id, "compromisso": comp})
        return {"ok": True, "tx": tx["id"]}

    # --------------------------------------------------------------- demonstração

    def _direto(self, caminho, corpo):
        """Envia algo inválido a cada vizinho e coleta o que responderam."""
        with self.trava:
            vivos = [v for v in self.vizinhos if v.vivo and self._fala_com(v)]
        respostas = []
        for v in vivos:
            try:
                r = self._http(v.url + caminho, corpo)
                respostas.append({"no": v.nome, "ok": bool(r.get("ok")), "motivo": str(r.get("motivo", ""))})
            except OSError as e:
                respostas.append({"no": v.nome, "ok": False, "motivo": f"sem resposta ({e})"})
        return respostas

    def _eleicoes_em(self, fases, eid=None):
        prox = self.chain.altura + 1
        lista = [i for i, e in self.chain.estado.eleicoes.items() if fase(e, prox) in fases]
        if eid:
            lista = [i for i in lista if i == eid]
        return lista

    def admin(self, c):
        acao = c.get("acao")
        metodo = getattr(self, "_adm_" + str(acao), None)
        if metodo is None:
            raise ErroUso("ação desconhecida")
        if acao in ("fora_da_vez", "equivocar", "censurar") and not self.mesario:
            raise ErroUso("este controle só existe em mesário")
        return metodo(c) or {"ok": True}

    def _adm_pausar(self, c):
        with self.trava:
            if self.pausado:
                return
            self.pausado = True
        self.evento("pausado", "Nó pausado: não responde, não produz e não repassa nada")

    def _adm_retomar(self, c):
        with self.trava:
            if not self.pausado:
                return
            self._livre_de_perda_ate = time.time() + 4 * self.genesis.slot_s
            alvos = list(self.vizinhos)
        self.evento("retomado", "Nó retomado: buscando os blocos que perdi")
        self.pronto.clear()
        self.pausado = False

        def voltar():
            # Só volta a produzir depois de tentar sincronizar.
            for v in alvos:
                if self._fala_com(v):
                    try:
                        self._heartbeat_ok(v, self._http(v.url + "/api/tip"), 0)
                    except (OSError, KeyError, TypeError):
                        pass
            self.pronto.set()
        threading.Thread(target=voltar, daemon=True).start()

    def _adm_latencia(self, c):
        ms = c.get("ms")
        if type(ms) is not int or not 0 <= ms <= 3000:
            raise ErroUso("latência deve ficar entre 0 e 3000 ms")
        self.latencia_ms = ms

    def _adm_particao(self, c):
        ids = c.get("ids")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ErroUso("informe ids (lista)")
        with self.trava:
            self.particao = set(ids)
            nomes = [v.nome for v in self.vizinhos if v.id in self.particao]
        self.evento("particao", "Partição ativa: parei de falar com " + ", ".join(nomes)
                    if nomes else "Partição desfeita: voltei a falar com todos")

    def _adm_fora_da_vez(self, c):
        with self.trava:
            slot = self.slot_atual()
            if consensus.lider(self.genesis, slot)["endereco"] == self.id:
                slot += 1
            if consensus.lider(self.genesis, slot)["endereco"] == self.id:
                raise ErroUso("só existe um mesário: toda vez é minha")
            b = consensus.montar_bloco(self.genesis, self.carteira, self.chain.ponta,
                                       self.chain.altura, slot, [], time.time() * 1000)
        self.evento("bloco_rejeitado", f"DEMONSTRAÇÃO: propus um bloco no slot {slot}, que é de "
                                       f"{consensus.lider(self.genesis, slot)['nome']}")
        return {"ok": True, "respostas": self._direto("/api/block", b)}

    def _adm_equivocar(self, c):
        self.equivocar_armado = True
        return {"ok": True, "aviso": "Vou assinar dois blocos na minha próxima vez."}

    def _adm_censurar(self, c):
        ids = c.get("enderecos")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ErroUso("informe enderecos (lista)")
        with self.trava:
            self.censurados = set(ids)

    def _enviar_maliciosa(self, tipo, data):
        with self.trava:
            tx = self._montar_tx(tipo, data)
        respostas = self._direto("/api/tx", tx)
        motivos = sorted({r["motivo"] for r in respostas if not r["ok"]})
        self.evento("tx_rejeitada", f"DEMONSTRAÇÃO: minha transação {tipo} foi recusada: "
                    + ("; ".join(motivos) or "nenhum vizinho respondeu"))
        return {"ok": True, "respostas": respostas}

    def _adm_voto_duplo(self, c):
        with self.trava:
            # Usa um voto já confirmado, para todos os nós já conhecerem o primeiro.
            alvo = [i for i in self._eleicoes_em(("votacao",))
                    if self.id in self.chain.estado.eleicoes[i]["compromissos"]]
        if not alvo:
            raise ErroUso("vote primeiro em uma eleição aberta e espere o voto entrar em um bloco")
        return self._enviar_maliciosa("votar", {
            "eleicao_id": alvo[-1],
            "compromisso": calcular_compromisso(alvo[-1], "BR", secrets.token_hex(32), self.id)})

    def _adm_fora_do_prazo(self, c):
        with self.trava:
            alvo = self._eleicoes_em(("revelacao", "encerrada"))
        if not alvo:
            raise ErroUso("ainda não há eleição com a votação terminada")
        return self._enviar_maliciosa("votar", {
            "eleicao_id": alvo[-1],
            "compromisso": calcular_compromisso(alvo[-1], "BR", secrets.token_hex(32), self.id)})

    def _adm_revelar_diferente(self, c):
        with self.trava:
            alvo = [i for i in self._eleicoes_em(("revelacao",))
                    if self.id in self.chain.estado.eleicoes[i]["compromissos"]]
            if not alvo:
                raise ErroUso("só funciona durante a revelação de uma eleição em que você votou")
            eid = alvo[-1]
            e = self.chain.estado.eleicoes[eid]
            s = self.segredos.obter(eid, e["compromissos"][self.id]["hash"])
            if not s:
                raise ErroUso("não tenho o segredo deste voto")
            outra = next(n["numero"] for n in e["chapas"] if n["numero"] != s["escolha"])
        return self._enviar_maliciosa("revelar", {
            "eleicao_id": eid, "escolha": outra, "segredo": s["segredo"]})

    # ----------------------------------------------------------- dados para o painel

    def _slots_perdidos(self):
        """Slots vazios por mesário na cadeia principal. Ignora pausas da rede inteira."""
        limite = self.slot_atual() - 2
        chave = (self.chain.ponta, limite)
        if self._perdidos_cache[0] == chave:
            return self._perdidos_cache[1]
        n = {m["endereco"]: 0 for m in self.genesis.mesarios}

        def contar(a, b):
            if b - a - 1 <= MAX_LACUNA:
                for s in range(a + 1, b):
                    n[consensus.lider(self.genesis, s)["endereco"]] += 1
        for alt in range(2, self.chain.altura + 1):
            contar(self.chain.bloco(alt - 1)["slot"], self.chain.bloco(alt)["slot"])
        if self.chain.altura:
            contar(self.chain.bloco(self.chain.altura)["slot"], limite + 1)
        self._perdidos_cache = (chave, n)
        return n

    def _linha_do_tempo(self, atual):
        por_slot, slots_blocos = {}, []
        for alt in range(self.chain.altura, max(0, self.chain.altura - 25), -1):
            b = self.chain.bloco(alt)
            por_slot[b["slot"]] = alt
            slots_blocos.append(b["slot"])
        slots_blocos.sort()

        def rede_parada(s):
            # Lacuna enorme entre dois blocos = a rede inteira estava desligada.
            antes = max((x for x in slots_blocos if x < s), default=None)
            depois = min((x for x in slots_blocos if x > s), default=atual)
            return antes is not None and depois - antes - 1 > MAX_LACUNA
        primeiro = self.chain.bloco(1)["slot"] if self.chain.altura else atual
        saida = []
        for s in range(max(0, atual - 19), atual + 1):
            m = consensus.lider(self.genesis, s)
            if (m["endereco"], s) in self.chain.equivocacoes:
                st = "suspeito"
            elif s in por_slot:
                st = "produzido"
            elif s < primeiro or rede_parada(s):
                st = "sem_rede"
            else:
                st = "aguardando" if s >= atual - 1 else "perdido"
            saida.append({"slot": s, "lider": m["nome"], "status": st,
                          "altura": por_slot.get(s), "atual": s == atual})
        return saida

    def _resumo_bloco(self, h):
        b = self.chain.blocos[h]
        return {"hash": h, "height": b["height"], "slot": b["slot"], "ts": b["ts"],
                "proposer": self.nome_de(b["proposer"]) if b["height"] else "gênese",
                "n_tx": len(b["txs"]), "tipos": [t["type"] for t in b["txs"]]}

    def _resumo_eleicao(self, eid, e):
        alt = self.chain.altura
        f = fase(e, alt + 1)
        fim = e["fim_votacao"] if f == "votacao" else e["fim_revelacao"]
        restam = max(0, fim - alt) if f != "encerrada" else 0
        a = apurar(e, alt)
        meu = e["compromissos"].get(self.id)
        meu_tx = meu["tx"] if meu else next(
            (p["tx"]["id"] for p in self.pendentes.values()
             if p["tx"]["type"] == "votar" and p["tx"]["from"] == self.id
             and p["tx"]["data"].get("eleicao_id") == eid), None)
        return {
            "id": eid, "titulo": e["titulo"], "chapas": e["chapas"], "criador": self.nome_de(e["criador"]),
            "fase": f, "altura": e["altura"], "fim_votacao": e["fim_votacao"],
            "fim_revelacao": e["fim_revelacao"],
            "blocos_restantes": restam, "segundos_restantes": restam * self.genesis.slot_s,
            "votantes": a["total_votantes"], "revelados": len(e["revelacoes"]),
            # O resultado só sai no fim, para não haver parcial na tela.
            "apuracao": a if a["final"] else None,
            "meu_voto": {"tx": meu_tx, "bloco": self.chain.tx_altura.get(meu_tx),
                         "revelado": self.id in e["revelacoes"]} if meu_tx else None,
        }

    def estado_api(self):
        with self.trava:
            est, alt, atual = self.chain.estado, self.chain.altura, self.slot_atual()
            lid = consensus.lider(self.genesis, atual)
            blocos = [self._resumo_bloco(h) for h in self.chain.principal[-30:]]
            dts = [b["ts"] for b in blocos if b["height"] > 0]
            medio = (dts[-1] - dts[0]) / (len(dts) - 1) / 1000 if len(dts) > 1 else None
            perdidos = self._slots_perdidos()
            agora_ms = int(time.time() * 1000)
            recentes, i = 0, alt
            while i > 0 and self.chain.bloco(i)["ts"] > agora_ms - 120000:
                recentes += len(self.chain.bloco(i)["txs"])
                i -= 1
            lat = self._lat_proprios or self._lat_todos
            suspeitos = {p for p, _ in self.chain.equivocacoes}
            produzidos = {}
            for h in self.chain.principal[1:]:
                p = self.chain.blocos[h]["proposer"]
                produzidos[p] = produzidos.get(p, 0) + 1
            return {
                "no": {"nome": self.nome, "id": self.id, "pubkey": self.carteira.pubkey,
                       "role": self.role, "mesario": self.mesario,
                       "eleitor": self.id in est.eleitores, "pausado": self.pausado,
                       "anuncio": self.anuncio},
                "agora": agora_ms, "altura": alt, "ponta": self.chain.ponta,
                "estado_hash": est.hash(), "slot": atual, "slot_s": self.genesis.slot_s,
                "slot_resta_ms": consensus.inicio_slot(self.genesis, atual + 1) * 1000 - agora_ms,
                "vez": lid["nome"], "minha_vez": lid["endereco"] == self.id,
                "params": self.genesis.params,
                "mesarios": [{"nome": m["nome"], "id": m["endereco"],
                              "produzidos": produzidos.get(m["endereco"], 0),
                              "perdidos": perdidos[m["endereco"]],
                              "suspeito": m["endereco"] in suspeitos} for m in self.genesis.mesarios],
                "slots": self._linha_do_tempo(atual),
                "blocos": blocos,
                "eleitores": [{"id": i, "nome": e["nome"], "matricula": e["matricula"]}
                              for i, e in est.eleitores.items()],
                "eleicoes": [self._resumo_eleicao(i, e)
                             for i, e in list(est.eleicoes.items())[-20:]][::-1],
                "eleicoes_pendentes": sum(p["tx"]["type"] == "criar_eleicao"
                                          for p in self.pendentes.values()),
                "eventos": list(self.eventos)[-120:][::-1],
                "mempool": [{"id": i, "type": p["tx"]["type"], "de": self.nome_de(p["tx"]["from"]),
                             "idade": round(time.time() - p["chegada"])}
                            for i, p in list(self.pendentes.items())[:50]],
                "mempool_total": len(self.pendentes),
                "vizinhos": [{"id": v.id, "nome": v.nome, "url": v.url, "vivo": v.vivo,
                              "altura": v.altura, "rtt": v.rtt,
                              "particionado": v.id in self.particao} for v in self.vizinhos],
                "metricas": {
                    "tempo_medio_bloco": medio, "slots_perdidos": sum(perdidos.values()),
                    "latencia_voto": sum(lat) / len(lat) if lat else None,
                    "latencias_proprias": list(self._lat_proprios),
                    "tx_min": recentes / 2, "reorgs": self.reorgs,
                    "gossip_enviadas": self.gossip_enviadas,
                    "gossip_recebidas": self.gossip_recebidas},
                "demo": {"latencia_ms": self.latencia_ms, "particao": list(self.particao),
                         "censurados": list(self.censurados),
                         "equivocar_armado": self.equivocar_armado},
            }

    # --------------------------------------------------------------------- início

    def iniciar(self):
        """Sobe o servidor HTTP e as linhas de execução de fundo. Não bloqueia."""
        self.servidor = Servidor((self.host, self.porta), _criar_handler(self))
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()
        for v in list(self.vizinhos):
            self._iniciar_vizinho(v)
        threading.Thread(target=self._laco_tarefas, daemon=True).start()
        if self.mesario:
            threading.Thread(target=self._laco_produtor, daemon=True).start()

        def ficar_pronto():
            # Antes de produzir, tenta falar com todos: evita criar um ramo ao reiniciar.
            fim = time.time() + 8
            while time.time() < fim and any(v.tentativas == 0 for v in list(self.vizinhos)):
                time.sleep(0.2)
            self._livre_de_perda_ate = time.time() + 2 * self.genesis.slot_s
            self.pronto.set()
        threading.Thread(target=ficar_pronto, daemon=True).start()
        print(f"[{self.nome}] painel em http://localhost:{self.porta}  ({self.role})", flush=True)


class Servidor(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128
    # No Windows, reutilizar o endereço deixaria dois nós na mesma porta sem erro.
    allow_reuse_address = os.name != "nt"


ROTAS_P2P = {"/api/tip", "/api/hashes", "/api/chain", "/api/tx", "/api/block", "/api/peers/register"}
ROTAS_DONO = {"/api/votar", "/api/criar_eleicao", "/api/cadastrar_eleitor", "/api/admin"}


def _criar_handler(no):
    # Em container, o navegador chega pelo gateway do Docker, e não por 127.0.0.1.
    carteira_aberta = os.environ.get("URNACHAIN_CARTEIRA_ABERTA") == "1"

    class Handler(BaseHTTPRequestHandler):
        timeout = 20

        def log_message(self, *a):
            pass

        def _responder(self, obj, codigo=200):
            self._bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8", codigo)

        def _bytes(self, dados, tipo, codigo=200):
            try:
                self.send_response(codigo)
                self.send_header("Content-Type", tipo)
                self.send_header("Content-Length", str(len(dados)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(dados)
            except OSError:
                pass  # o outro lado desistiu de esperar

        def _bloqueado(self, caminho):
            """Nó pausado ou do outro lado da partição não responde ao P2P."""
            if caminho not in ROTAS_P2P:
                return False
            if no.pausado or self.headers.get(CABECALHO_NO) in no.particao:
                self._responder({"ok": False, "motivo": "indisponível"}, 503)
                return True
            return False

        def _eh_dono(self):
            """As rotas da carteira só aceitam o próprio computador.

            Host e Origin barram páginas de terceiros abertas no navegador do usuário.
            """
            try:
                host = urlparse("//" + self.headers.get("Host", "")).hostname
            except ValueError:
                return False
            origem = self.headers.get("Origin")
            if host not in ("localhost", "127.0.0.1", "::1"):
                return False
            if origem and origem != "http://" + self.headers.get("Host", ""):
                return False
            return carteira_aberta or self.client_address[0] in ("127.0.0.1", "::1")

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if self._bloqueado(u.path):
                return
            try:
                if u.path in ("/", "/index.html"):
                    with open(PAINEL, "rb") as f:
                        return self._bytes(f.read(), "text/html; charset=utf-8")
                if u.path == "/api/state":
                    return self._responder(no.estado_api())
                if u.path == "/api/tip":
                    with no.trava:
                        r = {"id": no.id, "nome": no.nome, "rede": no.genesis.hash,
                             "altura": no.chain.altura, "ponta": no.chain.ponta}
                    return self._responder(r)
                if u.path == "/api/hashes":
                    de = max(0, int(q.get("from", 0)))
                    with no.trava:
                        hs = no.chain.principal[de:]
                    return self._responder({"from": de, "hashes": hs})
                if u.path == "/api/chain":
                    de = max(1, int(q.get("from", 1)))
                    with no.trava:
                        bs = [no.chain.blocos[h] for h in no.chain.principal[de:de + 200]]
                    return self._responder({"blocos": bs})
                if u.path == "/api/bloco":
                    with no.trava:
                        b = no.chain.blocos.get(q.get("hash"))
                        nome = no.nome_de(b["proposer"]) if b and b["height"] else "gênese"
                    if not b:
                        return self._responder({"ok": False, "motivo": "bloco desconhecido"}, 404)
                    return self._responder({"bloco": b, "hash": q["hash"], "proposer_nome": nome})
                self._responder({"ok": False, "motivo": "rota inexistente"}, 404)
            except ValueError:
                self._responder({"ok": False, "motivo": "parâmetro inválido"}, 400)

        def do_POST(self):
            caminho = urlparse(self.path).path
            try:
                tam = int(self.headers.get("Content-Length", 0))
                if not 0 <= tam <= MAX_CORPO:
                    return self._responder({"ok": False, "motivo": "corpo grande demais"}, 413)
                bruto = self.rfile.read(tam)
                if self._bloqueado(caminho):
                    return
                corpo = json.loads(bruto or b"{}")
            except (ValueError, RecursionError):
                return self._responder({"ok": False, "motivo": "JSON inválido"}, 400)
            except OSError:
                return
            if caminho in ROTAS_DONO and not self._eh_dono():
                return self._responder({"ok": False, "motivo": "permitido só neste computador"}, 403)
            if not isinstance(corpo, dict):
                return self._responder({"ok": False, "motivo": "esperado um objeto JSON"}, 400)
            origem = self.headers.get(CABECALHO_NO)
            try:
                if caminho == "/api/tx":
                    with no.trava:
                        no.gossip_recebidas += 1
                    ok, msg = no.receber_tx(corpo, origem)
                    r = {"ok": ok, "motivo": msg}
                elif caminho == "/api/block":
                    with no.trava:
                        no.gossip_recebidas += 1
                    st, msg = no.receber_bloco(corpo, origem)
                    r = {"ok": st != "invalido", "status": st, "motivo": msg}
                elif caminho == "/api/peers/register":
                    r = no.registrar(corpo)
                elif caminho == "/api/votar":
                    r = no.votar(corpo.get("eleicao_id"), corpo.get("escolha"))
                elif caminho == "/api/criar_eleicao":
                    tx = no.enviar_tx("criar_eleicao", {"titulo": corpo.get("titulo"),
                                                        "chapas": corpo.get("chapas")})
                    r = {"ok": True, "tx": tx["id"]}
                elif caminho == "/api/cadastrar_eleitor":
                    tx = no.enviar_tx("cadastrar_eleitor", {
                        k: corpo.get(k) for k in ("pubkey", "nome", "matricula")})
                    r = {"ok": True, "tx": tx["id"]}
                elif caminho == "/api/admin":
                    r = no.admin(corpo)
                else:
                    return self._responder({"ok": False, "motivo": "rota inexistente"}, 404)
                self._responder(r)
            except ErroUso as e:
                self._responder({"ok": False, "motivo": str(e)}, 400)

    return Handler
