"""Gênese: o ponto de partida comum a todos os nós (quem valida, quem vota e os parâmetros)."""
import json
import os
import re
import unicodedata

from .crypto import canonico, endereco, sha256_hex

PARAMS_PADRAO = {"votacao_blocos": 40, "revelacao_blocos": 20, "max_tx_bloco": 100}


def slug(nome: str) -> str:
    """Transforma um nome em algo seguro para nome de arquivo: "João Só" -> "joao-so"."""
    s = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "no"


class Genesis:
    def __init__(self, dados: dict):
        self.dados = dados
        self.genesis_time = int(dados["genesis_time"])
        self.slot_s = int(dados["slot_s"])
        self.params = {**PARAMS_PADRAO, **dados.get("params", {})}
        self.mesarios = [
            {"nome": m["nome"], "pubkey": m["pubkey"], "endereco": endereco(m["pubkey"])}
            for m in dados["mesarios"]
        ]
        self.eleitores = [
            {**e, "endereco": endereco(e["pubkey"])} for e in dados["eleitores"]
        ]
        self.mesario_por_end = {m["endereco"]: m for m in self.mesarios}
        # O hash do gênese identifica a rede: quem tem outro gênese está em outra rede.
        self.hash = sha256_hex(canonico(dados))

    @classmethod
    def carregar(cls, caminho):
        if not os.path.exists(caminho):
            raise SystemExit(
                f"Gênese não encontrado em {caminho}. Rode antes: python setup.py --usuario SeuNome"
            )
        with open(caminho, encoding="utf-8") as f:
            return cls(json.load(f))

    def nome_de(self, end, estado=None):
        """Nome legível de um endereço (só para exibição)."""
        if end in self.mesario_por_end:
            return self.mesario_por_end[end]["nome"]
        if estado is not None and end in estado.eleitores:
            return estado.eleitores[end]["nome"]
        return end[:10] + "…"
