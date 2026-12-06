"""Sobe mesários e bots como processos locais (alternativa sem Docker).

    python simular_local.py                          (Ctrl+C encerra tudo)
    python main.py --name Bernardo --local           (em outro terminal)
"""
import argparse
import os
import subprocess
import sys
import time

from setup import BOTS

RAIZ = os.path.dirname(os.path.abspath(__file__))


def subir(pasta="data", n_mesarios=3, base=8000, com_bots=True, usuario_na_lista=True, extras=(),
          silencioso=False):
    """Inicia os processos. `extras` são nós eleitores comuns. Devolve [(nome, porta, processo)]."""
    nos = [(f"mesario-{i + 1}", "mesario", None) for i in range(n_mesarios)]
    if com_bots:
        nos += [(nome, "bot", perfil) for nome, perfil in BOTS]
    nos += [(nome, "eleitor", None) for nome in extras]
    portas = [base + 1 + i for i in range(len(nos))]
    todas = portas + ([base] if usuario_na_lista else [])
    saida = subprocess.DEVNULL if silencioso else None
    procs = []
    for (nome, role, perfil), porta in zip(nos, portas):
        cmd = [sys.executable, os.path.join(RAIZ, "main.py"), "--name", nome, "--port", str(porta),
               "--role", role, "--data", pasta, "--no-browser", "--peers",
               ",".join(f"http://127.0.0.1:{p}" for p in todas if p != porta)]
        if perfil:
            cmd += ["--perfil", perfil]
        procs.append((nome, porta, subprocess.Popen(cmd, stdout=saida, stderr=saida)))
    return procs


def derrubar(procs):
    for _, _, p in procs:
        p.terminate()
    for _, _, p in procs:
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    a = argparse.ArgumentParser(description="Rede local da UrnaChain")
    a.add_argument("--data", default="data")
    a.add_argument("--silencioso", action="store_true")
    op = a.parse_args()
    if not os.path.exists(os.path.join(op.data, "genesis.json")):
        raise SystemExit("Rode antes: python setup.py --usuario SeuNome")
    procs = subir(op.data, silencioso=op.silencioso)
    for nome, porta, _ in procs:
        print(f"{nome:18} http://localhost:{porta}")
    print("\nAgora, em outro terminal: python main.py --name SeuNome --local\nCtrl+C encerra a rede.")
    try:
        while any(p.poll() is None for _, _, p in procs):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        derrubar(procs)


if __name__ == "__main__":
    main()
