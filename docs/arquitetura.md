# UrnaChain: arquitetura e decisões de projeto

Este documento explica como o sistema funciona e por que ele foi feito assim. Ele foi escrito
para quem nunca estudou blockchain.

## 1. Ideia em uma frase

Vários computadores (nós) guardam cada um uma cópia da mesma lista de blocos. Cada bloco traz
transações da eleição (criar eleição, votar, revelar voto). Só alguns nós autorizados, os
**mesários**, podem acrescentar blocos, e eles fazem isso **em rodízio**. Todo nó confere tudo
sozinho, então ninguém precisa confiar cegamente em ninguém.

## 2. Arquitetura

```mermaid
flowchart LR
  subgraph PC["Computador do usuário"]
    U["Nó Bernardo<br/>(cliente: urna + painel)"]
    B["Navegador"] -- "HTTP /api/state, /api/votar" --> U
  end
  subgraph D["Docker"]
    M1["mesario-1"]
    M2["mesario-2"]
    M3["mesario-3"]
    E1["bots eleitores ×5"]
  end
  U <-- "gossip de tx e blocos<br/>heartbeat /api/tip<br/>sync /api/hashes, /api/chain" --> M1
  U <--> M2
  U <--> M3
  U <--> E1
  M1 <--> M2
  M2 <--> M3
  M1 <--> M3
  M1 <--> E1
```

Cada nó é o **mesmo programa** (`main.py`), com papéis diferentes:

| Papel no enunciado | Quem faz | Onde no código |
|---|---|---|
| **Cliente** | eleitor humano ou bot: monta, assina e envia transações | `node.py` (`votar`, `enviar_tx`), `bot.py`, `static/index.html` |
| **Servidor** | todo nó: guarda a cadeia, valida, responde às rotas HTTP | `node.py` (`Handler`), `chain.py` |
| **Coordenação** | mesários: o rodízio Aura decide quem ordena as transações | `consensus.py`, `node.py` (`_laco_produtor`) |

### Módulos

| Arquivo | Responsabilidade |
|---|---|
| `crypto.py` | JSON canônico, SHA-256, chaves Ed25519, endereço = `"U" + sha256(pubkey)[:39]` |
| `genesis.py` | lê o `genesis.json`: mesários, eleitores iniciais, `genesis_time`, parâmetros |
| `protocol.py` | transações, regras, estado, fases, commit-reveal, apuração |
| `consensus.py` | slot, líder do slot, montagem e validação de blocos |
| `chain.py` | árvore de blocos (com forks), escolha do ramo, cache de estados, arquivo em disco |
| `node.py` | rede: HTTP, gossip, mempool, produtor, heartbeat, sincronização, API |
| `bot.py` | comportamento dos eleitores automáticos |
| `segredos.py` | guarda em disco o segredo de cada voto, para revelar depois |

## 3. Protocolo

### Transação

```json
{"type": "votar", "from": "U3f…", "pubkey": "a1…", "nonce": 4, "ts": 1765000000000,
 "data": {"eleicao_id": "…", "compromisso": "…"}, "id": "sha256(...)", "sig": "Ed25519(...)"}
```

- `id` = SHA-256 do JSON canônico sem `id` e `sig`. `sig` = assinatura Ed25519 do `id`.
- `from` precisa ser o endereço da `pubkey`. Ninguém assina em nome de outro.
- `nonce` é um contador por conta: 0, 1, 2… Uma transação repetida (replay) é recusada.
- **JSON canônico**: chaves em ordem alfabética, sem espaços, UTF-8. Assim todos os nós e o
  navegador calculam o mesmo hash.

### Tipos e regras

| Tipo | Quem pode | Regras |
|---|---|---|
| `cadastrar_eleitor` | só mesário | `{pubkey, nome, matricula}`. Endereço e matrícula inéditos. Mesário não pode virar eleitor. |
| `criar_eleicao` | eleitor cadastrado | `{titulo, chapas}`: exatamente 2 chapas, números de 2 dígitos, diferentes entre si e de "00". O id da eleição é o id da tx. Votação: blocos `h+1 … h+V`. Revelação: `h+V+1 … h+V+R` (V = 40, R = 20). |
| `votar` | eleitor cadastrado | `{eleicao_id, compromisso}`. Só na votação. **Um por eleitor por eleição.** |
| `revelar` | quem votou | `{eleicao_id, escolha, segredo}`. Só na revelação. O hash precisa bater com o compromisso. Uma vez só. |

`escolha` é um número de 2 dígitos ou `"BR"` (branco). Um número que não é de nenhuma chapa
conta como **nulo**.

**Apuração** (`protocol.apurar`): votos por chapa, brancos, nulos, compromissos não revelados e
total de votantes. Ela é calculada a partir do estado. Vira "final" quando a revelação termina.

### Bloco

```json
{"height": 12, "prev": "<hash do pai>", "slot": 345, "ts": 1765000035120,
 "proposer": "<endereço do mesário>", "txs": [...], "txroot": "sha256(txs)", "sig": "…"}
```

`hash = sha256(cabeçalho canônico)`, em que o cabeçalho é `height, prev, slot, ts, proposer,
txroot`. A `sig` é a assinatura do mesário sobre esse hash. O `txroot` cobre as transações
inteiras, assinaturas incluídas.

## 4. Consenso Aura (item c do enunciado)

### O problema

Os nós precisam concordar sobre **a ordem** das transações. Sem isso, um nó poderia contar o voto
de alguém e outro não, ou dois nós poderiam aceitar votos duplicados em ordens diferentes.

### A solução: Prova de Autoridade com rodízio

Numa blockchain **permissionada**, os validadores são conhecidos de antemão. Aqui são os
mesários listados no `genesis.json`, como numa mesa eleitoral. Não existe mineração (Prova de
Trabalho): a autoridade vem da identidade, comprovada pela assinatura.

O Aura divide o tempo em **slots** de `slot_s` segundos (3 s):

```
slot  = floor((agora − genesis_time) / slot_s)
líder = mesarios[slot mod N]
```

Todo nó faz essa conta sozinho e chega ao mesmo líder. Ninguém precisa trocar mensagens para
decidir de quem é a vez. Isso faz do Aura um algoritmo de **exclusão mútua por fichas no
tempo**: a "ficha" de produzir bloco passa de mesário em mesário a cada slot.

### Produção (`node._laco_produtor`, `node._produzir`)

1. O mesário acorda no começo de cada slot.
2. Se for o líder, pega até 100 transações válidas da mempool, monta o bloco sobre a ponta,
   assina e espalha por gossip.
3. Ele produz **mesmo sem transações**, porque a altura da cadeia é o relógio da eleição.
4. Se o líder está fora do ar, o slot fica **vazio** e o próximo líder segue normalmente. O
   painel conta os slots perdidos por mesário.

### Validação (`consensus.verificar_cabecalho` + `consensus.validar_e_executar`)

Um bloco só é aceito se:

- o pai (`prev`) é conhecido e `height = altura do pai + 1`;
- `slot > slot do pai` (no máximo um bloco por slot em cada ramo);
- `slot ≤ slot_atual_local + 1`, uma tolerância de 1 slot para relógios um pouco adiantados;
- `ts` está dentro do intervalo do slot;
- `proposer` é o líder daquele slot e a **assinatura** confere;
- `txroot` bate e **todas** as transações valem, aplicadas em ordem sobre o estado do pai.

### Escolha de ramo (fork choice, `chain.adicionar`)

Se surgirem dois ramos (por partição ou atraso de rede), vale o **mais longo**. No empate,
vale o de **menor hash**, uma regra que todo nó aplica igual. Trocar de ramo é uma
**reorganização** (reorg): as transações do ramo abandonado voltam para a mempool.

### Equivocação

Se o mesmo mesário assina **dois blocos diferentes no mesmo slot**, os nós guardam os dois como
prova (`chain.vistos`, `chain.equivocacoes`) e geram o evento `equivocacao`. O painel marca o
mesário como suspeito. Detectamos, mas não punimos.

### Que falhas o Aura tolera

- **Falha por parada (crash):** sim. Enquanto houver um mesário vivo, a cadeia anda, só mais
  devagar (slots vazios).
- **Partição:** cada lado com mesários continua. Ao juntar, todos ficam com o ramo mais longo.
- **Mesário bizantino:** parcialmente. Ele não consegue forjar votos (assinaturas), inventar
  regras (todos validam) nem produzir fora da vez. Mas ele pode equivocar (detectado), deixar de
  produzir ou censurar (os outros incluem a transação na vez deles). O Aura simples **não tem
  finalidade imediata**: um bloco pode ser trocado numa reorg.

## 5. Commit-reveal

| Fase | O que vai para a rede | Quem sabe a escolha |
|---|---|---|
| Votação | `compromisso = sha256(eleicao_id \| escolha \| segredo \| endereço)` | só o eleitor |
| Revelação | `escolha` + `segredo` | todos |

- O **segredo** (256 bits aleatórios) impede adivinhar a escolha testando "13", "45", "BR"…
- O **endereço** dentro do hash impede copiar o compromisso de outro eleitor. Quem copia não
  consegue revelar, porque o hash dele daria diferente (teste `test_compromisso_copiado`).
- **Revelação automática** (`node._revelar_automatico`): quando a eleição entra na revelação,
  o nó envia `revelar` sozinho com o segredo salvo em `data/segredos/<nome>.json`. O arquivo
  sobrevive a reinícios.
- Durante a votação ninguém sabe o resultado parcial. Isso impede que uma parcial influencie
  quem ainda não votou e impede que um mesário censure votos **de uma chapa**.

## 6. Mecanismos de apoio

- **Gossip** (`node.espalhar`): toda transação ou bloco novo é repassado a todos os vizinhos
  vivos. Quem já conhece a mensagem não repassa de novo (deduplicação pelo id ou hash). Cada
  vizinho tem uma fila com o instante de entrega, para simular **latência** no envio.
- **Heartbeat e detecção de falhas** (`node._laco_heartbeat`): `GET /api/tip` a cada 2 s.
  Depois de 3 falhas seguidas, o vizinho é marcado caído (`vizinho_caiu`). Quando volta,
  aparece `vizinho_voltou`. O heartbeat também mede o RTT.
- **Membership** (`POST /api/peers/register`): ao conhecer um vizinho, o nó se apresenta. O
  outro lado só aceita o endereço se ele responder. Assim nomes internos do Docker, que o seu
  computador não alcança, não viram vizinhos mortos.
- **Sincronização** (`node.sincronizar`): se um vizinho está à frente (ou na mesma altura com
  outra ponta), o nó pede `/api/hashes`, acha o último bloco em comum e baixa o resto com
  `/api/chain`, validando um a um. Um bloco órfão (pai desconhecido) também dispara o sync.
- **Mempool** (`node._reconstruir_mempool`): cada transação é validada contra o estado da ponta
  mais as pendentes. Ela expira em 120 s e é revalidada a cada bloco ou reorg. Transações
  "prematuras" (nonce futuro, eleição que ainda não chegou) esperam em vez de serem descartadas.
  O nó reenvia as próprias transações a cada 4 s até entrarem num bloco.

## 7. Decisões de projeto e motivos

| Decisão | Motivo |
|---|---|
| PoA/Aura em vez de PoW ou PBFT | Numa eleição de CA os validadores são conhecidos (mesários). PoW gastaria energia à toa. PBFT exige várias rodadas de mensagens por bloco. O Aura é simples de explicar e de mostrar no painel. |
| Fases medidas em **altura de bloco** | A altura é igual em todos os nós. Com relógio, cada nó poderia achar que a votação fechou num momento diferente. |
| Estado recalculado a partir dos blocos | É a forma de garantir **determinismo**: mesmos blocos, mesmo estado, mesma apuração. Nenhuma validação usa `random` ou o relógio (exceto a tolerância de slot). |
| Bloco produzido mesmo vazio | Sem isso, a eleição pararia quando ninguém votasse. |
| Empate de ramos pelo menor hash | Regra que todos aplicam igual, sem depender de quem recebeu o bloco primeiro. |
| `ts` do bloco preso ao intervalo do slot | Impede um mesário de mentir a hora do bloco. |
| Ed25519 e endereço derivado da chave | Assinaturas curtas e rápidas, e a identidade não pode ser forjada. |
| HTTP/JSON com biblioteca padrão | Fácil de inspecionar com `curl` e de mostrar no relatório. Sem frameworks. |
| Regras do voto checadas antes do nonce | Um ataque recusado mostra o motivo real ("voto duplo") em vez de um detalhe técnico de ordem. |
| Cadeia salva em disco (`data/chain/`) | Ao reiniciar, o nó não perde nada e não arrisca assinar outro bloco num slot que já usou. |
| Mesário só produz depois de tentar sincronizar | Evita criar um ramo velho logo depois de ligar ou de sair de uma pausa. |
| Rotas da carteira só para o próprio computador | Um vizinho não pode votar com a sua chave nem mexer nos controles. |

## 8. Desafios e soluções

- **Relógios diferentes.** O Aura depende de os nós concordarem sobre o slot. Solução: tolerância
  de 1 slot para blocos "do futuro" e `ts` validado contra o slot. O resto do protocolo usa
  altura, não relógio. Entre Windows e WSL2 o relógio pode escorregar depois de hibernar
  (`wsl --shutdown` resolve).
- **Forks.** Aparecem com latência alta ou partição. Solução: a cadeia guarda todos os ramos
  (`chain.blocos`), escolhe o melhor pela regra fixa e, numa reorg, devolve as transações
  abandonadas para a mempool.
- **Revelação automática.** Era preciso guardar o segredo de forma que sobrevivesse a reinícios
  e casasse com o voto que realmente entrou na cadeia. Solução: `segredos.py` grava em disco,
  indexado por eleição **e** compromisso, antes de enviar o voto. Se a revelação se perder
  (vizinho atrasado ainda fora da fase), o nó reenvia.
- **Docker ↔ computador.** Os containers chamam uns aos outros pelo nome do serviço, mas o seu
  computador não enxerga esses nomes. Solução: o seu nó fala com eles por `127.0.0.1:8001..8008`
  e se anuncia como `host.docker.internal:8000`, e os vizinhos são identificados pelo endereço da
  carteira, não pela URL. O nó do usuário escuta em `0.0.0.0` (é preciso liberar o firewall).
- **Ordem de chegada das mensagens.** Com gossip, um voto pode chegar antes do bloco que cria a
  eleição. Solução: transações "prematuras" esperam na mempool em vez de serem descartadas.

## 9. Limitações

- **Sigilo depois da revelação.** Depois de revelado, o voto fica ligado ao endereço do eleitor.
  O endereço é um pseudônimo, mas quem souber de quem é a chave descobre o voto. Sigilo total
  exigiria assinatura cega, criptografia homomórfica ou mixnets (trabalhos futuros).
- **Sem finalidade imediata.** Um bloco recente pode ser desfeito numa reorg. Uma aplicação real
  esperaria alguns blocos ou usaria um mecanismo de finalidade (como o GRANDPA).
- **Bizantino parcial.** O Aura tolera parada, mas um mesário malicioso pode equivocar (só
  detectamos), atrasar ou censurar temporariamente. Não há punição nem remoção de mesário.
- **Sybil.** Ninguém cria eleitores falsos à vontade porque o cadastro é permissionado (gênese +
  mesários). Em troca, é preciso confiar nos mesários para cadastrar só quem é aluno.
- **Abstenção visível.** Quem não revela aparece como "não revelado". Um eleitor que desiste
  depois de votar não é punido.
- **Chaves compartilhadas no volume.** Para a demonstração, todas as chaves ficam em `data/keys`,
  montado em todos os containers. Num sistema real, cada participante guardaria só a sua.
- **Escala.** Cada nó fala com todos (sem topologia parcial) e recalcula o estado em memória.
  Isso basta para dezenas de nós, não para milhares.

## 10. Mapa do enunciado

| Item | Onde está |
|---|---|
| **a)** Tecnologia de SD: blockchain | `chain.py` (cadeia de blocos ligados por hash), `crypto.py`, `protocol.py` |
| **b)** Cliente | `node.votar`, `node.enviar_tx`, `bot.Bot`, urna em `static/index.html` |
| **b)** Servidor | `node.Node` + `_criar_handler` (rotas HTTP), `chain.Chain` |
| **b)** Coordenação | `consensus.lider`, `node._laco_produtor`, `node._produzir` |
| **b)** Comunicação entre nós | `node.espalhar`/`_laco_envio` (gossip), `_laco_heartbeat`, `sincronizar`, `registrar` |
| **c)** Mecanismo escolhido: consenso PoA/Aura | `consensus.py` inteiro, `chain.adicionar` (fork choice), `chain.anotar_assinado` (equivocação). Seção 4 deste documento. |
| **c)** Mecanismos de apoio | gossip, heartbeat (`_laco_heartbeat`, `_heartbeat_falhou`), sync (`sincronizar`), commit-reveal (`protocol.calcular_compromisso`, `_tx_votar`, `_tx_revelar`, `node._revelar_automatico`) |
| **d)** Decisões, desafios, soluções | seções 7 a 9 deste documento |
| Testes | `tests/test_protocolo.py`, `tests/test_consenso.py` |
| Experimentos (vazão × latência) | `experimentos.py`, `resultados/` |
