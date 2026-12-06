 # UrnaChain

Eleição de Centro Acadêmico sobre uma **blockchain permissionada** com consenso **PoA
(Authority Round, ou Aura)**. Trabalho final de Sistemas Distribuídos (UFPI).

- Cada eleição tem **2 chapas** (nome + número de 2 dígitos), voto **branco** e voto **nulo**.
- O voto é **secreto** durante a votação, graças ao **commit-reveal**: na rede só vai um hash,
  e a escolha é revelada depois.
- Cada eleitor vota **uma vez** por eleição. Não dá para trocar nem desfazer o voto.
- Só os **mesários** listados no gênese produzem blocos, um de cada vez, em rodízio.
- O painel de cada nó mostra e **explica** tudo o que acontece na rede.

## Tutorial para o grupo: do zero até o painel aberto

Este caminho **não precisa de Docker**: tudo roda como programas comuns no seu computador.
Funciona no Windows, no Mac e no Linux. Leva uns 10 minutos na primeira vez.

### 1. Instalar o Python (só na primeira vez)

- Baixe o Python 3.10 ou mais novo em <https://www.python.org/downloads/>.
- **Windows:** na primeira tela do instalador, marque **"Add python.exe to PATH"** antes de
  clicar em *Install Now*.
- Para conferir, abra um terminal e digite `python --version`. Deve aparecer `Python 3.1x.x`.
  - No Windows, se der "python não é reconhecido", tente `py --version` e use `py` no lugar de
    `python` em todos os comandos abaixo.
  - No Mac e no Linux, use `python3` no lugar de `python`.

### 2. Baixar o código

- No GitHub, clique em **Code → Download ZIP** e extraia a pasta (por exemplo, na Área de
  Trabalho). Quem usa git pode fazer `git clone` com o endereço do repositório.

### 3. Abrir um terminal dentro da pasta

- **Windows:** abra a pasta `UrnaChain` no Explorador de Arquivos, clique na barra de endereço,
  digite `cmd` e aperte Enter. Ou abra a pasta no VS Code e use *Terminal → Novo Terminal*.
- **Mac:** clique com o botão direito na pasta → *Serviços → Novo Terminal na Pasta*.

### 4. Instalar a única dependência

```
python -m pip install -r requirements.txt
```

Opcional, só para gerar os gráficos dos experimentos: `python -m pip install matplotlib`.

### 5. Criar a sua rede (troque `SeuNome` pelo seu nome, sem espaços)

Para gravar o vídeo, use a eleição curta (~1 min de votação + ~30 s de revelação):

```
python setup.py --usuario SeuNome --reset --votacao 20 --revelacao 10
```

Sem `--votacao`/`--revelacao`, a eleição dura uns 3 minutos (padrão do trabalho).
O nome não pode ser `mesario-1`, `mesario-2`, `mesario-3` nem o de um bot.
**Cada um cria a própria rede.** As chaves ficam na pasta `data/`, que não vai para o GitHub.

### 6. Ligar a rede (dois terminais abertos na pasta)

Terminal 1 (mesários e bots):

```
python simular_local.py
```

Terminal 2 (o seu nó, com a urna):

```
python main.py --name SeuNome --local
```

O painel abre sozinho em <http://localhost:8000>. Se não abrir, cole o endereço no navegador.
Os outros nós ficam em:

| Endereço | Nó |
|---|---|
| <http://localhost:8001> | mesario-1 |
| <http://localhost:8002> | mesario-2 |
| <http://localhost:8003> | mesario-3 |
| <http://localhost:8004> a <http://localhost:8008> | bots: Ana (fiel A), Bruno (fiel B), Iara (indecisa), Tadeu (atrasado), Alice (apressada) |

Em poucos segundos o rodízio de blocos começa, e em uns 20 s um bot cria a primeira eleição.

### 7. Desligar

Aperte `Ctrl+C` nos dois terminais. A cadeia fica salva: ao ligar de novo (passo 6), ela continua
de onde parou. Para começar do zero, repita o passo 5 (com `--reset`).

### Problemas comuns

| Sintoma | Solução |
|---|---|
| `python` não é reconhecido | Use `py` (Windows) ou `python3` (Mac/Linux), ou reinstale o Python marcando *Add to PATH*. |
| `No module named 'cryptography'` | Rode o passo 4 com o mesmo comando (`python`, `py` ou `python3`) que você usa para rodar o projeto. |
| "Não consegui usar a porta 8000" | Já tem um nó aberto. Feche os terminais antigos (ou `Ctrl+C`) e tente de novo. |
| "Gênese não encontrado" | Faltou o passo 5, ou o terminal não está dentro da pasta `UrnaChain`. |
| Painel mostra "Este nó não está cadastrado" | O nome do passo 6 está diferente do usado no passo 5. Use exatamente o mesmo. |
| Blocos param ou aparecem muitos slots perdidos | O computador suspendeu ou está muito ocupado. Desligue tudo (`Ctrl+C`) e ligue de novo. |
| Painel sem "Mesário malicioso" | Esses botões só aparecem nos painéis dos mesários (portas 8001 a 8003). |

O roteiro do vídeo, com o que fazer e o que falar, está em **[ROTEIRO_VIDEO.txt](ROTEIRO_VIDEO.txt)**.

## Peças

| Peça | Onde roda | O que faz |
|---|---|---|
| `mesario-1..3` | containers Docker | validam e produzem blocos (servidores/coordenação) |
| 5 eleitores-bot | containers Docker | votam sozinhos, cada um com um perfil |
| seu nó (`Bernardo`) | seu computador | você vota pela urna do painel (cliente) |

Todos os nós falam entre si por **HTTP/JSON**. Dá para inspecionar com `curl`, por exemplo
`curl http://localhost:8001/api/tip`.

## Requisitos

- Python 3.10 ou mais novo
- `pip install -r requirements.txt` (só a biblioteca `cryptography`)
- Para a rede em containers: Docker Desktop (no Windows, com WSL2)
- Opcional, para os gráficos dos experimentos: `pip install matplotlib`

## Como rodar com Docker (Windows)

1. **Gerar chaves e gênese** (uma vez só):
   ```
   python setup.py --usuario Bernardo
   ```
   Isso cria `data/genesis.json` e `data/keys/`. Rodar de novo não muda nada.
   Para começar do zero: `python setup.py --usuario Bernardo --reset`.

2. **Subir mesários e bots:**
   ```
   docker compose up --build -d
   ```

3. **Subir o seu nó**, fora do Docker:
   ```
   python main.py --name Bernardo --docker
   ```
   O painel abre sozinho em <http://localhost:8000>.

4. **Painéis dos outros nós:** <http://localhost:8001> a <http://localhost:8003> (mesários) e
   <http://localhost:8004> a <http://localhost:8008> (bots).

5. **Desligar:** `Ctrl+C` no seu nó e `docker compose down`.
   A cadeia fica salva em `data/chain/`. Ao religar, a rede continua de onde parou.

### Firewall do Windows

Os containers precisam alcançar o seu nó em `host.docker.internal:8000`. Na primeira vez, o
Windows pergunta se o Python pode receber conexões. Responda **Permitir** em redes
**privadas**. Se você recusou sem querer, rode no PowerShell **como administrador**:

```
New-NetFirewallRule -DisplayName "UrnaChain 8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Private
```

Sinal de que está bloqueado: nos painéis dos containers, o nó "Bernardo" aparece como
"nunca respondeu".

### Relógio

O rodízio usa o relógio de cada máquina. O Docker Desktop costuma manter o WSL2 em dia. Se os
mesários começarem a recusar blocos com "slot no futuro" depois de o computador hibernar, rode
`wsl --shutdown` e suba os containers de novo.

## Alternativa sem Docker

Tudo como processos locais, nas mesmas portas:

```
python setup.py --usuario Bernardo
python simular_local.py                  (terminal 1: mesários e bots)
python main.py --name Bernardo --local   (terminal 2: seu nó)
```

## Roteiro de demonstração

O roteiro completo do vídeo (9 min, 3 pessoas, com falas) está em
[ROTEIRO_VIDEO.txt](ROTEIRO_VIDEO.txt). Abaixo vai a lista resumida de tudo que dá para mostrar.

Sugestão: deixe lado a lado o painel do seu nó (8000) e o de um mesário (8001). Cada evento do
log pode ser clicado para mostrar a explicação do conceito.

1. **Apresentar a rede (1 min).** Mostre o topo: altura, slot atual, de quem é a vez e
   vizinhos vivos. Na seção **Rodízio dos mesários**, mostre M1 → M2 → M3 se alternando a cada
   3 s. Clique no `?` para ver a explicação do Aura.
2. **Abrir um bloco.** Na faixa **Blockchain**, clique num bloco. Mostre `prev`, o hash e a
   assinatura, e clique em **Recalcular SHA-256 no navegador**: o navegador confere o hash sozinho.
3. **Criar uma eleição.** Em **Eleições → Criar eleição**, preencha o título e as 2 chapas.
   O evento `eleicao_criada` aparece quando ela entra num bloco.
4. **Votar.** Na **Urna**, digite o número (o nome da chapa aparece), ou um número inexistente
   ("VOTO NULO"), ou BRANCO, e aperte **CONFIRMA**. Mostre o comprovante: primeiro "na
   mempool", depois "confirmado no bloco #N". Mostre que a eleição diz quantos votaram, mas não
   em quem.
5. **Eleitor malicioso.** Em **Painel de demonstração**, clique em **Votar duas vezes**. Cada
   vizinho recusa com o motivo "voto duplo". Faça o mesmo com **Votar fora do prazo**.
6. **Falha de um mesário.** No painel do mesario-2 (8002), clique em **Pausar este nó**. No
   painel 8001 aparecem `vizinho_caiu` e depois `slot_perdido` (o slot de M2 fica vermelho), mas
   a rede continua. Clique em **Retomar**: aparecem `vizinho_voltou` no 8001 e `sync` no 8002.
7. **Partição e reorganização.** No painel do mesario-1, clique em **Isolar de todos**. Espere
   uns 20 s: ele produz sozinho um ramo curto (1 em cada 3 slots), e o resto da rede produz um
   ramo mais longo. Clique em **Desfazer partição**: o mesario-1 mostra `reorg` e adota o ramo
   mais longo.
8. **Mesário malicioso.**
   - **Propor bloco fora da vez**: todos recusam, com "bloco fora da vez".
   - **Equivocar na próxima vez**: na vez dele, o mesário assina dois blocos para o mesmo slot.
     Os outros nós mostram `equivocacao` com as duas provas, e o slot fica amarelo.
   - **Censurar eleitor**: escolha um eleitor. O voto dele entra mesmo assim, no bloco de
     outro mesário. Explique que o commit-reveal impede a censura por chapa.
9. **Revelação e apuração.** Quando a votação fecha, a eleição entra em "revelação" e os nós
   revelam sozinhos. Agora o botão **Revelar escolha diferente** mostra a recusa: "a revelação
   não bate com o compromisso". No fim, aparece o gráfico com chapas, brancos, nulos e não
   revelados. Abra o painel de outro nó: a apuração é idêntica.
10. **Latência.** Coloque o slider de latência em 2500 ms em dois mesários. Aparecem `fork` e
    `reorg`, e as métricas mostram o tempo entre blocos e a latência do voto subindo.

Dica: com V = 40 e R = 20 blocos, cada eleição dura uns 3 minutos. Os bots criam uma nova
eleição pouco depois de a anterior acabar.

## Experimentos para o relatório

```
pip install matplotlib        (opcional)
python experimentos.py        (~15 min; use --janela 30 para ir mais rápido)
```

O script sobe uma rede local nova para cada cenário (portas 9101 em diante), cria eleições, faz os
eleitores votarem num ritmo fixo e mede: tempo médio entre blocos, latência de confirmação do
voto, slots perdidos, reorganizações e votos confirmados por minuto. Cenários:

- latência simulada de 0, 500, 1000 e 2000 ms;
- 0, 1 e 2 mesários fora do ar;
- 3, 5 e 7 mesários.

A saída é `resultados/experimentos.csv` e, com matplotlib, `resultados/experimento_*.png`.
Para rodar só um grupo: `python experimentos.py --grupos latencia` (ou `falhas`, `mesarios`).
Não deixe o computador suspender durante a medição: isso distorce os números.

## Testes

```
python -m unittest -v
```

## Rotas HTTP

| Rota | Para quê |
|---|---|
| `GET /api/tip` | heartbeat: id, rede, altura e ponta |
| `GET /api/hashes?from=N` | hashes da cadeia principal (sincronização) |
| `GET /api/chain?from=N` | blocos a partir da altura N (até 200) |
| `POST /api/tx`, `POST /api/block` | gossip de transações e blocos |
| `POST /api/peers/register` | um nó se apresenta |
| `POST /api/votar` `{eleicao_id, escolha}` | carteira: votar |
| `POST /api/criar_eleicao` `{titulo, chapas}` | carteira: criar eleição |
| `POST /api/cadastrar_eleitor` `{pubkey, nome, matricula}` | carteira (só mesário) |
| `POST /api/admin` `{acao, ...}` | controles de demonstração |
| `GET /api/state`, `GET /` | painel |

As rotas da carteira e de demonstração só aceitam pedidos do próprio computador.

Mais detalhes em [docs/arquitetura.md](docs/arquitetura.md).
