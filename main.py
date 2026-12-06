"""Linha de comando de um nó da UrnaChain.

    python main.py --name Bernardo --docker    rede em containers
    python main.py --name Bernardo --local     rede em processos locais (simular_local.py)
"""
import argparse
import os
import sys
import threading
import time
import webbrowser

from urnachain.bot import PERFIS, Bot
from urnachain.genesis import Genesis
from urnachain.node import Node


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description="Nó da UrnaChain")
    p.add_argument("--name", required=True, help="nome do participante (o mesmo do setup.py)")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--peers", default="", help="URLs dos vizinhos separadas por vírgula")
    p.add_argument("--advertise", help="URL pela qual os outros nós me alcançam")
    p.add_argument("--role", choices=["mesario", "eleitor", "bot"])
    p.add_argument("--perfil", choices=PERFIS, help="comportamento do bot")
    p.add_argument("--docker", action="store_true", help="nó do usuário com a rede em containers")
    p.add_argument("--local", action="store_true", help="nó do usuário com a rede em processos locais")
    p.add_argument("--host", help="endereço de escuta")
    p.add_argument("--data", default="data")
    p.add_argument("--no-browser", action="store_true")
    a = p.parse_args()
    if a.role == "bot" and not a.perfil:
        p.error("--role bot exige --perfil")

    vizinhos = [u.strip() for u in a.peers.split(",") if u.strip()]
    anuncio, host = a.advertise, a.host
    if a.docker or a.local:
        vizinhos += [f"http://127.0.0.1:{porta}" for porta in range(8001, 8009)]
    if a.docker:
        # Os containers chegam ao nó pelo nome que o Docker Desktop dá ao computador.
        anuncio = anuncio or f"http://host.docker.internal:{a.port}"
        host = host or "0.0.0.0"
    no = Node(Genesis.carregar(os.path.join(a.data, "genesis.json")), a.name, a.port, vizinhos,
              anuncio or f"http://127.0.0.1:{a.port}", a.data, role=a.role, host=host or "127.0.0.1")
    try:
        no.iniciar()
    except OSError as e:
        raise SystemExit(f"Não consegui usar a porta {a.port}: {e}")
    if a.role == "bot":
        Bot(a.port, a.perfil).iniciar()
    if (a.docker or a.local) and not a.no_browser:
        threading.Timer(1, webbrowser.open, [f"http://localhost:{a.port}"]).start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("Nó encerrado.")


if __name__ == "__main__":
    main()
