"""Gera as chaves e o genesis.json. Rode uma vez antes de subir a rede.

    python setup.py --usuario Bernardo
    python setup.py --usuario Bernardo --reset     (gênese novo, apaga cadeia e segredos)
    python setup.py --usuario Bernardo --reset --votacao 20 --revelacao 10   (eleição de ~1,5 min)
"""
import argparse
import json
import os
import shutil
import sys
import time

from urnachain.crypto import Wallet
from urnachain.genesis import PARAMS_PADRAO, slug

# nome e perfil de cada eleitor-bot
BOTS = [
    ("Ana Fiel", "fiel_A"), ("Bruno Fiel", "fiel_B"), ("Iara Indecisa", "indeciso"),
    ("Tadeu Atrasado", "atrasado"), ("Alice Apressada", "apressado"),
]


def gerar(pasta, usuario, n_mesarios=3, slot_s=3, params=None, reset=False):
    """Cria o gênese. Retorna (caminho, foi_criado). Chaves existentes são reaproveitadas."""
    caminho = os.path.join(pasta, "genesis.json")
    if reset:
        for sub in ("chain", "segredos"):
            shutil.rmtree(os.path.join(pasta, sub), ignore_errors=True)
    elif os.path.exists(caminho):
        return caminho, False

    def pub(nome):
        return Wallet.load_or_create(os.path.join(pasta, "keys", slug(nome) + ".key")).pubkey

    mesarios = [f"mesario-{i + 1}" for i in range(n_mesarios)]
    eleitores = [n for n, _ in BOTS] + [usuario]
    todos = mesarios + eleitores
    if len({slug(n) for n in todos}) != len(todos):
        raise SystemExit("O nome do usuário coincide com o de um mesário ou bot. Escolha outro.")
    dados = {
        "rede": "urnachain",
        "genesis_time": int(time.time()),
        "slot_s": slot_s,
        "mesarios": [{"nome": n, "pubkey": pub(n)} for n in mesarios],
        "eleitores": [
            {"nome": n, "matricula": f"2026{i + 1:04d}", "pubkey": pub(n)}
            for i, n in enumerate(eleitores)
        ],
        "params": {**PARAMS_PADRAO, **(params or {})},
    }
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)
    return caminho, True


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description="Gera chaves e gênese da UrnaChain")
    p.add_argument("--usuario", default="Bernardo")
    p.add_argument("--data", default="data")
    p.add_argument("--reset", action="store_true", help="cria um gênese novo e apaga a cadeia salva")
    p.add_argument("--votacao", type=int, default=PARAMS_PADRAO["votacao_blocos"],
                   help="blocos de votação por eleição (padrão 40, ~2 min)")
    p.add_argument("--revelacao", type=int, default=PARAMS_PADRAO["revelacao_blocos"],
                   help="blocos de revelação por eleição (padrão 20, ~1 min)")
    a = p.parse_args()
    if not (3 <= a.votacao <= 10000 and 2 <= a.revelacao <= 10000):
        p.error("use pelo menos 3 blocos de votação e 2 de revelação")
    caminho, novo = gerar(a.data, a.usuario, reset=a.reset,
                          params={"votacao_blocos": a.votacao, "revelacao_blocos": a.revelacao})
    if novo:
        print(f"Gênese criado em {caminho}")
        return
    print(f"{caminho} já existe: nada foi alterado. Use --reset para criar outro "
          "(também vale para mudar --votacao/--revelacao).")
    with open(caminho, encoding="utf-8") as f:
        nomes = [e["nome"] for e in json.load(f)["eleitores"]]
    if a.usuario not in nomes:
        print(f"Atenção: {a.usuario} não está neste gênese. Use --reset ou peça cadastro a um mesário.")


if __name__ == "__main__":
    main()
