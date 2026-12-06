# UrnaChain: resumo do projeto

Trabalho final (3ª nota) de Sistemas Distribuídos, UFPI, Prof. José Torres Neto. Entrega em 7/12.
Entregáveis: relatório técnico, vídeo da aplicação funcionando e apresentação.

## O que é

Eleição de Centro Acadêmico sobre uma blockchain permissionada com consenso **PoA/Aura**.
Mecanismos de apoio: gossip, heartbeat, sincronização e commit-reveal. O painel precisa ser
**educativo**: mostra e explica cada evento.

## Decisões fixas (não mudar sem combinar com o grupo)

- Qualquer eleitor cadastrado cria eleição. Sempre **2 chapas** (nome + número de 2 dígitos,
  diferentes e ≠ "00"), mais branco, e número inexistente = nulo.
- Voto secreto por **commit-reveal**: `sha256(eleicao_id|escolha|segredo|endereco)`.
- Um voto por eleitor por eleição. Não dá para trocar nem desfazer.
- Só os mesários do gênese produzem blocos (rodízio Aura). Eleitores iniciais no gênese, e um
  mesário pode cadastrar novos.
- Limitação aceita: depois da revelação, o voto fica ligado ao endereço (pseudônimo).
- O nó do usuário roda fora do Docker. Mesários e bots rodam em containers.

## Restrições técnicas

- Python 3.10+, só biblioteca padrão + `cryptography`. `http.server` (ThreadingHTTPServer) e
  `urllib` com `ProxyHandler({})`. Nada de frameworks.
- Nós conversam por HTTP/JSON. Painel em HTML/CSS/JS puro (`urnachain/static/index.html`),
  com polling de `/api/state` a cada 1 s.
- Tudo em português: interface, logs e comentários.
- **Determinismo do consenso é sagrado:** validação e estado não usam `random` nem relógio,
  exceto a tolerância de slot (`slot <= slot_atual + 1`).

## Parâmetros

`slot_s = 3`, 3 mesários, V = 40 blocos de votação, R = 20 de revelação, máximo de 100 tx por
bloco. Mempool com TTL de 120 s. Heartbeat a cada 2 s, e 3 falhas = vizinho caído.

## Estrutura

```
setup.py            chaves + data/genesis.json (--reset recomeça)
main.py             nó (--name --port --peers --advertise --role --perfil --docker --local --no-browser)
simular_local.py    rede em processos locais
experimentos.py     cenários → resultados/experimentos.csv (+ PNG com matplotlib)
urnachain/          crypto, genesis, protocol, consensus, chain, node, bot, segredos, static/index.html
tests/              unittest: protocolo e consenso
docs/arquitetura.md arquitetura, protocolo, Aura, decisões, desafios, limitações, mapa a–d
```

Dados em `data/`: `genesis.json`, `keys/`, `chain/` (blocos salvos) e `segredos/`.

## Como rodar

```
python setup.py --usuario Bernardo
docker compose up --build -d
python main.py --name Bernardo --docker          (painel em localhost:8000)
```

Sem Docker: `python simular_local.py` e `python main.py --name Bernardo --local`.
Testes: `python -m unittest`. Roteiro do vídeo: README.md.

## Cuidados ao mexer no código

- Toda regra nova de transação vai em `protocol.py`. Ela valida tudo antes de mudar o estado
  (cada `_tx_*` devolve a função que aplica a mudança).
- Nunca falar com a rede segurando `node.trava`.
- Qualquer coisa nova que entre no hash precisa de JSON canônico (`crypto.canonico`).
