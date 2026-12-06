"""Cofre local dos segredos de voto. Fica em disco para o nó poder revelar após reiniciar."""
import json
import os
import threading


class Segredos:
    """Guarda {eleicao_id: {compromisso: {escolha, segredo}}}.

    A chave inclui o compromisso: se uma tentativa de voto expirar e o eleitor tentar de novo,
    o nó revela exatamente o voto que entrou na cadeia.
    """

    def __init__(self, caminho):
        self.caminho = caminho
        self._trava = threading.Lock()
        self._d = {}
        if os.path.exists(caminho):
            with open(caminho, encoding="utf-8") as f:
                self._d = json.load(f)

    def guardar(self, eleicao_id, compromisso, escolha, segredo):
        with self._trava:
            self._d.setdefault(eleicao_id, {})[compromisso] = {
                "escolha": escolha, "segredo": segredo}
            os.makedirs(os.path.dirname(os.path.abspath(self.caminho)), exist_ok=True)
            tmp = self.caminho + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._d, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.caminho)

    def obter(self, eleicao_id, compromisso):
        with self._trava:
            return self._d.get(eleicao_id, {}).get(compromisso)
