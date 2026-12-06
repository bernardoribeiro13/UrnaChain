"""Experimentos para o relatório: como os parâmetros do consenso afetam vazão e latência.

Para cada cenário, o script sobe uma rede local nova (sem Docker), cria eleições, faz os
eleitores votarem num ritmo fixo durante uma janela de tempo e mede:
  - tempo médio entre blocos
  - latência de confirmação de voto (do envio até entrar num bloco)
  - slots perdidos
  - reorganizações
  - votos confirmados por minuto

    python experimentos.py                 (todos os cenários, ~15 min)
    python experimentos.py --janela 30     (mais rápido, menos preciso)

Saída: resultados/experimentos.csv e, se o matplotlib estiver instalado, gráficos PNG.
"""
import argparse
import csv
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request

from setup import BOTS, gerar
from simular_local import derrubar, subir

_abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))
BASE = 9100                       # portas diferentes das da demonstração
ELEITORES = [n for n, _ in BOTS]  # nós eleitores comuns, controlados por este script
VOTOS_POR_ELEITOR = 5


def get(porta, caminho):
    with _abridor.open(f"http://127.0.0.1:{porta}{caminho}", timeout=10) as r:
        return json.loads(r.read())


def post(porta, caminho, corpo):
    req = urllib.request.Request(f"http://127.0.0.1:{porta}{caminho}", json.dumps(corpo).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with _abridor.open(req, timeout=10) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return json.loads(e.read())


def esperar(condicao, limite, passo=0.5):
    fim = time.time() + limite
    while time.time() < fim:
        try:
            if condicao():
                return True
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(passo)
    return False


def cenario(nome, n_mesarios=3, latencia=0, fora=0, janela=60, pasta="resultados/_rede", base=BASE):
    print(f"\n== {nome}: {n_mesarios} mesários, latência {latencia} ms, {fora} fora do ar")
    shutil.rmtree(pasta, ignore_errors=True)
    gerar(pasta, "Observador", n_mesarios=n_mesarios,
          params={"votacao_blocos": 1000, "revelacao_blocos": 10})
    procs = subir(pasta, n_mesarios, base, com_bots=False, usuario_na_lista=False,
                  extras=ELEITORES, silencioso=True)
    portas_m = [p for _, p, _ in procs[:n_mesarios]]
    portas_e = [p for _, p, _ in procs[n_mesarios:]]
    todas = portas_m + portas_e
    try:
        if not esperar(lambda: all(get(p, "/api/state")["altura"] >= 2 for p in todas), 90):
            raise RuntimeError("a rede não subiu")
        for p in todas:
            post(p, "/api/admin", {"acao": "latencia", "ms": latencia})
        for p in portas_m[:fora]:
            post(p, "/api/admin", {"acao": "pausar"})
        # Cada eleitor cria uma eleição; os votos vão para elas.
        for i, p in enumerate(portas_e):
            post(p, "/api/criar_eleicao", {"titulo": f"Experimento {i}", "chapas": [
                {"nome": "Chapa Byte", "numero": "13"}, {"nome": "Chapa Kernel", "numero": "45"}]})
        if not esperar(lambda: len(get(portas_e[0], "/api/state")["eleicoes"]) == len(portas_e), 90):
            raise RuntimeError("as eleições não foram confirmadas")
        eleicoes = [e["id"] for e in get(portas_e[0], "/api/state")["eleicoes"]]
        reorgs0 = sum(get(p, "/api/state")["metricas"]["reorgs"] for p in todas if p not in portas_m[:fora])

        # Janela de medição: votos espalhados nos primeiros 2/3 da janela.
        fila = [(p, eid) for eid in eleicoes for p in portas_e][: VOTOS_POR_ELEITOR * len(portas_e)]
        t0 = time.time()
        intervalo = janela * 2 / 3 / len(fila)
        for k, (p, eid) in enumerate(fila):
            time.sleep(max(0, t0 + k * intervalo - time.time()))
            post(p, "/api/votar", {"eleicao_id": eid, "escolha": "13" if k % 2 else "45"})
        time.sleep(max(0, t0 + janela - time.time()))
        t1 = time.time()

        s = get(portas_e[0], "/api/state")
        blocos, de = [], 1
        while True:
            lote = get(portas_e[0], f"/api/chain?from={de}")["blocos"]
            if not lote:
                break
            blocos += lote
            de += len(lote)
        na_janela = [b for b in blocos if t0 * 1000 <= b["ts"] <= t1 * 1000]
        intervalos = [(b["ts"] - a["ts"]) / 1000 for a, b in zip(na_janela, na_janela[1:])]
        slot_s = s["slot_s"]
        slots_janela = int(janela // slot_s)
        votos = sum(t["type"] == "votar" for b in na_janela for t in b["txs"])
        lats = [x for p in portas_e for x in get(p, "/api/state")["metricas"]["latencias_proprias"]]
        reorgs = sum(get(p, "/api/state")["metricas"]["reorgs"]
                     for p in todas if p not in portas_m[:fora]) - reorgs0
        linha = {
            "cenario": nome, "mesarios": n_mesarios, "latencia_ms": latencia, "fora_do_ar": fora,
            "janela_s": janela, "blocos": len(na_janela),
            "tempo_medio_bloco_s": round(sum(intervalos) / len(intervalos), 2) if intervalos else "",
            "latencia_voto_s": round(sum(lats) / len(lats), 2) if lats else "",
            "latencia_voto_max_s": round(max(lats), 2) if lats else "",
            "slots_perdidos": max(0, slots_janela - len(na_janela)),
            "reorgs": reorgs,
            "votos_enviados": len(fila), "votos_confirmados": votos,
            "votos_por_min": round(votos / (janela / 60), 1),
            # Diagnóstico: onde caem o primeiro e o último bloco dentro da janela.
            "primeiro_bloco_s": round(na_janela[0]["ts"] / 1000 - t0, 1) if na_janela else "",
            "ultimo_bloco_s": round(na_janela[-1]["ts"] / 1000 - t0, 1) if na_janela else "",
        }
        print("   ", linha)
        return linha
    finally:
        derrubar(procs)


def graficos(linhas, pasta):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib não instalado: só o CSV foi gerado.")
        return
    grupos = [("latencia", "latencia_ms", "Latência simulada (ms)"),
              ("falhas", "fora_do_ar", "Mesários fora do ar"),
              ("mesarios", "mesarios", "Número de mesários")]
    medidas = [("tempo_medio_bloco_s", "Tempo médio entre blocos (s)"),
               ("latencia_voto_s", "Latência de confirmação do voto (s)"),
               ("votos_por_min", "Votos confirmados por minuto"),
               ("slots_perdidos", "Slots perdidos na janela"),
               ("reorgs", "Reorganizações (soma dos nós)")]
    cor = "#3987e5"
    for grupo, eixo, rotulo in grupos:
        dados = sorted((l for l in linhas if l["grupo"] == grupo), key=lambda l: l[eixo])
        if not dados:
            continue
        fig, eixos = plt.subplots(1, len(medidas), figsize=(4 * len(medidas), 3.4))
        for ax, (m, titulo) in zip(eixos, medidas):
            xs = [str(l[eixo]) for l in dados]
            ys = [float(l[m]) if l[m] != "" else 0 for l in dados]
            barras = ax.bar(xs, ys, color=cor, width=0.6)
            ax.bar_label(barras, fmt="%g", fontsize=9, color="#333")
            ax.set_title(titulo, fontsize=10)
            ax.set_xlabel(rotulo, fontsize=9)
            ax.spines[["top", "right"]].set_visible(False)
            ax.grid(axis="y", alpha=0.25)
            ax.set_axisbelow(True)
            ax.set_ylim(0, max(ys) * 1.15 if max(ys) > 0 else 1)  # nunca eixo negativo
        fig.tight_layout()
        caminho = os.path.join(pasta, f"experimento_{grupo}.png")
        fig.savefig(caminho, dpi=130)
        plt.close(fig)
        print("gráfico:", caminho)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    a = argparse.ArgumentParser(description="Experimentos da UrnaChain")
    a.add_argument("--janela", type=int, default=60, help="segundos de medição por cenário")
    a.add_argument("--saida", default="resultados")
    a.add_argument("--grupos", default="latencia,falhas,mesarios",
                   help="quais grupos rodar, separados por vírgula")
    op = a.parse_args()
    os.makedirs(op.saida, exist_ok=True)
    rede = os.path.join(op.saida, "_rede")

    grupos = op.grupos.split(",")
    planos = [("latencia", f"latencia_{ms}", {"latencia": ms}) for ms in (500, 1000, 2000)]
    planos += [("falhas", f"fora_{k}", {"fora": k}) for k in (1, 2)]
    planos += [("mesarios", f"mesarios_{n}", {"n_mesarios": n}) for n in (5, 7)]
    planos = [("base", "base", {})] + [p for p in planos if p[0] in grupos]

    linhas = []
    for i, (grupo, nome, kw) in enumerate(planos):
        r = None
        for tentativa in range(2):
            # Portas novas a cada rodada: nada do cenário anterior atrapalha.
            base = BASE + 20 * (2 * i + tentativa)
            try:
                r = cenario(nome, janela=op.janela, pasta=f"{rede}_{i}_{tentativa}", base=base, **kw)
                break
            except (RuntimeError, OSError, ValueError, KeyError) as e:
                print(f"   falhou ({e}); tentando de novo" if tentativa == 0 else f"   falhou de novo ({e}); pulando")
        if r is None:
            continue
        if grupo == "base":
            linhas += [{"grupo": g, **r} for g in grupos]
        else:
            linhas.append({"grupo": grupo, **r})
    for d in os.listdir(op.saida):
        if d.startswith("_rede"):
            shutil.rmtree(os.path.join(op.saida, d), ignore_errors=True)
    if not linhas:
        raise SystemExit("Nenhum cenário terminou.")

    caminho = os.path.join(op.saida, "experimentos.csv")
    with open(caminho, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(linhas[0]))
        w.writeheader()
        w.writerows(linhas)
    print("\nCSV:", caminho)
    graficos(linhas, op.saida)


if __name__ == "__main__":
    main()
