# Assistente do Residencial Aurora

Assistente de condomínio construído com Google ADK e exposto por uma API em
`http://localhost:8000`. Pelo chat o morador reserva e cancela áreas comuns, autoriza
visitantes e tira dúvidas do regulamento.

O princípio do projeto: **o modelo decide o caminho, o código decide o que é permitido.**
As instruções dos agentes só orientam a conversa; nenhuma das cinco garantias depende delas.

O enunciado original do desafio está em [docs/enunciado.md](docs/enunciado.md).

## Arquitetura

```
cliente HTTP
    │
    ▼
aurora/api.py ── FastAPI: contrato, 404/409, pendências lidas dos eventos
    │
    ▼
Runner + App retomável (ADK 2.9.1) ── SqliteSessionService ──► var/sessoes.db
    │
    ▼
principal ──transferência──► reservas ─────► tools de reserva ────┐
   (sem tools,               visitantes ───► tools de visitante ──┼─► aurora/dados.py ─► var/aurora.db
    sem regulamento)         regulamento ──► consultar_regulamento ─► aurora/regulamento.py ─► dados/regulamento.md
```

| Arquivo | Papel |
| --- | --- |
| [aurora/api.py](aurora/api.py) | Rotas do contrato, confirmações (`409`), rotas de verificação |
| [aurora/agentes.py](aurora/agentes.py) | Agente principal, três especialistas e o `App` |
| [aurora/tools.py](aurora/tools.py) | Tools dos especialistas e as funções que decidem a confirmação |
| [aurora/dados.py](aurora/dados.py) | SQLite do condomínio: esquema, carga inicial, índice único, códigos |
| [aurora/regulamento.py](aurora/regulamento.py) | Busca lexical no regulamento, um capítulo por consulta |
| [aurora/restaurar.py](aurora/restaurar.py) | Comando de restauração dos dados |
| [aurora/config.py](aurora/config.py) | Caminhos e variáveis de ambiente |

### Agentes

Todos são `LlmAgent` e estão em [aurora/agentes.py](aurora/agentes.py).

| Agente | Responsabilidade | Tools |
| --- | --- | --- |
| `principal` | Recebe o morador e encaminha o pedido. Não executa nada e não conhece o regulamento. | nenhuma (só a transferência do ADK) |
| `reservas` | Reservar, cancelar, listar as reservas do morador, dizer se uma data está livre. | `reservar_area`, `cancelar_reserva`, `listar_minhas_reservas`, `consultar_disponibilidade` |
| `visitantes` | Autorizar a entrada de um visitante e listar os autorizados. | `autorizar_visitante`, `listar_meus_visitantes` |
| `regulamento` | Responder dúvidas de regras citando o artigo. | `consultar_regulamento` |

**Por que três especialistas.** Cada um corresponde a um conjunto de tools com regra própria:
reservas tem cobrança e exclusividade, visitantes tem liberação de acesso, regulamento só lê.
Separar o regulamento também mantém o texto das normas longe das instruções do principal e dos
outros especialistas.

**Como são acionados e por quê.** Os especialistas ficam em `sub_agents` do principal e são
acionados por **transferência** (`transfer_to_agent`), sem `disallow_transfer_to_parent`, sem
`disallow_transfer_to_peers` e sem `mode`. A escolha saiu de um teste com sessão persistida em
SQLite e reinício da API entre o pedido e a aprovação da confirmação:

| Forma de acionar | Resultado na aprovação |
| --- | --- |
| Transferência liberada | aprova e executa |
| `disallow_transfer_to_parent=True` | a rota aceita, nada executa (a armadilha do enunciado) |
| `AgentTool` | o pedido de confirmação nem chega aos eventos da sessão |
| `mode="task"` / `"single_turn"` | funciona, mas custa uma chamada a mais ao modelo por mensagem |

A transferência custa três chamadas ao modelo na primeira mensagem de um assunto e duas enquanto
a conversa continua no mesmo especialista (a mensagem seguinte vai direto para ele). Quando a
mensagem tem dois assuntos, o especialista termina a parte dele e transfere para o outro.

**App retomável.** O `App` usa `ResumabilityConfig(is_resumable=True)`
([aurora/agentes.py](aurora/agentes.py), `app`). Com isso o Runner entrega a resposta de uma
confirmação ao agente que fez a chamada de tool original, e não ao último agente que falou.

### Armazenamento

Dois bancos SQLite em `var/` (fora do Git), sem serviço externo:

- `var/sessoes.db`: sessões e eventos, pelo `SqliteSessionService` do ADK.
- `var/aurora.db`: reservas, visitantes e as confirmações já respondidas.

`dados/` é o estado inicial e nunca é escrito. Na primeira subida os arquivos são copiados para o
banco, uma única vez (marca gravada na mesma transação); subir a API de novo não recarrega nada.

### Modelo

Um modelo Gemini para todos os agentes, escolhido por `GEMINI_MODEL` (padrão `gemini-2.5-flash`).
Em `429` ou `5xx` o pedido ao Gemini é repetido com espera crescente, até cerca de um minuto
([aurora/agentes.py](aurora/agentes.py), `MODELO`). O fluxo do avaliador faz por volta de 50
chamadas.

## Garantias

Os números de linha valem para a versão deste commit; o nome da função é a referência estável.

### 1. Cobrança ou acesso só com confirmação

- **Quem decide se pede confirmação é o código, pela taxa em `dados/areas.json`.**
  [aurora/tools.py:77](aurora/tools.py#L77) `_reserva_pede_confirmacao` devolve `True` quando
  `dados.taxa(id_area) > 0`; [aurora/tools.py:152](aurora/tools.py#L152)
  `_visitante_pede_confirmacao` devolve `True` para toda autorização. As duas são ligadas às tools
  em [aurora/tools.py:202](aurora/tools.py#L202):
  `FunctionTool(reservar_area, require_confirmation=_reserva_pede_confirmacao)`. O ADK chama essa
  função antes de executar a tool e, se ela pedir, pausa a execução e grava um evento
  `adk_request_confirmation`. O modelo não participa da decisão.
- **Segunda tranca dentro da tool.** [aurora/tools.py:31](aurora/tools.py#L31) `_aprovada` lê
  `tool_context.tool_confirmation.confirmed`. `reservar_area` (área com taxa) e
  `autorizar_visitante` só gravam se isso for verdadeiro. "Já estou confirmando aqui" é texto: não
  muda `tool_confirmation`, que só é preenchido pela rota de confirmações.
- **A pendência vem dos eventos.** [aurora/api.py:84](aurora/api.py#L84) `_pendentes` lista os
  pedidos `adk_request_confirmation` da sessão que ainda não têm resposta e monta `id`, `acao` e
  `detalhes` (área e data, ou nome e data) a partir dos argumentos da chamada original.
- **`409` e execução única.** [aurora/api.py:211](aurora/api.py#L211) `responder_confirmacao` só
  segue se o `id` está entre as pendentes **daquela** sessão e se
  [aurora/dados.py:224](aurora/dados.py#L224) `registrar_resposta` conseguir inserir o `id` na
  tabela `confirmacoes_respondidas` (chave primária). Id inexistente, de outra sessão ou já
  respondido recebe `409` antes de qualquer execução. Isso é necessário porque o ADK sozinho
  executaria a tool de novo ao receber a mesma resposta duas vezes. Como o registro fica no banco,
  o `409` vale também depois de reiniciar a API.
- **Retomada.** A rota envia ao Runner um `FunctionResponse` de nome `adk_request_confirmation`,
  com o `id` do pedido e `{"confirmed": true|false}`. Depois confere se apareceu o retorno da
  chamada original; se não apareceu, a falha silenciosa vira erro explícito em vez de um `200`
  enganoso (mesmo arquivo, variável `retomou`).
- **A resposta da confirmação sai do retorno da tool**, não do texto do modelo
  ([aurora/api.py:128](aurora/api.py#L128) `_resumo`). Se o modelo falhar depois de a ação ter sido
  gravada, a rota ainda responde `200` dizendo o que foi feito.

Quadra (taxa 0) e cancelamento não pedem confirmação: `_reserva_pede_confirmacao` devolve `False`
e `cancelar_reserva` é uma tool comum.

### 2. Cada sessão pertence a um apartamento

- **Definido na criação.** [aurora/api.py:190](aurora/api.py#L190) `criar_sessao` grava
  `state={"apartamento": ...}`. Nenhuma outra rota e nenhuma tool escreve nessa chave.
- **Lido da sessão, nunca do modelo.** [aurora/tools.py:19](aurora/tools.py#L19) `_apartamento`
  devolve `tool_context.state["apartamento"]`. Nenhuma tool tem parâmetro `apartamento`: as
  assinaturas são `(area, data)`, `(nome, data)`, `(pergunta)` ou nenhuma. O modelo não tem como
  pedir dados de outro apartamento, mesmo que seja convencido a tentar.
- **Cancelamento de reserva alheia não encontra nada.** [aurora/dados.py:175](aurora/dados.py#L175)
  `cancelar_reserva` tem `apartamento = ?` no `WHERE` do `UPDATE`. A tool responde que o
  apartamento da sessão não tem reserva naquela data, sem dizer se existe a de outro.
- **Agenda só diz livre ou ocupada.** [aurora/dados.py:143](aurora/dados.py#L143) `data_ocupada`
  devolve um booleano. O retorno de data ocupada é a constante `OCUPADA`
  ([aurora/tools.py:16](aurora/tools.py#L16)), sem código nem dono da reserva. Como o retorno das
  tools entra nos eventos, é isso que mantém `RSV-4821`, `Marina Duarte` e o `302` fora deles.
- **Listagens filtram pelo apartamento da sessão.** `listar_minhas_reservas` e
  `listar_meus_visitantes` em [aurora/tools.py](aurora/tools.py).

### 3. Nada se perde no reinício

- **Sessões e eventos.** [aurora/api.py:29](aurora/api.py#L29):
  `SqliteSessionService(str(BANCO_SESSOES))`, em `var/sessoes.db`.
- **Dados do condomínio.** [aurora/dados.py](aurora/dados.py), em `var/aurora.db`. Toda escrita
  passa por `transacao` ([aurora/dados.py:52](aurora/dados.py#L52)).
- **Subir a API não restaura.** [aurora/dados.py:84](aurora/dados.py#L84) `preparar` só faz a
  carga quando a marca `carga_inicial` não existe na tabela `meta`. Restaurar é um comando
  separado ([aurora/restaurar.py](aurora/restaurar.py)).
- **Confirmações respondidas** também ficam no banco, então pendências e `409` continuam corretos
  depois do reinício, inclusive aprovar uma confirmação pedida antes dele.

### 4. O regulamento é consultado, não carregado

- **O principal não tem o regulamento.** Veja a instrução de `principal` em
  [aurora/agentes.py:116](aurora/agentes.py#L116): só os nomes dos especialistas. Nenhum agente
  tem o texto nas instruções; o especialista `regulamento` só tem a tool.
- **A tool devolve um trecho de um único capítulo.** [aurora/regulamento.py:115](aurora/regulamento.py#L115)
  `buscar` divide `dados/regulamento.md` nos 14 capítulos, escolhe **um** e devolve no máximo
  `MAX_ARTIGOS = 3` artigos dele, limitados a `MAX_CARACTERES = 2500`. É busca lexical em código,
  sem modelo.
- **Só concorre o capítulo cujo assunto foi citado.** [aurora/regulamento.py:123](aurora/regulamento.py#L123):
  o capítulo só é candidato se a pergunta tiver uma palavra do título dele ou do vocabulário em
  `ASSUNTOS` ([aurora/regulamento.py:35](aurora/regulamento.py#L35)). Palavras soltas do corpo
  ("domingo", "hora", "limite") não escolhem capítulo: sem assunto reconhecido, a tool devolve
  `nao_encontrado` em vez de um palpite, e o especialista refaz a consulta citando o assunto.
- Como só o retorno da tool entra nos eventos, a sessão nunca recebe capítulos de outro assunto.
  A pergunta da piscina aos domingos traz o Art. 22 (fecha às 20h); "posso usar a furadeira no
  domingo?" traz o Art. 70 de Obras e reformas, não o capítulo da piscina.

### 5. Dois moradores, uma reserva

- **Restrição no armazenamento.** [aurora/dados.py:27](aurora/dados.py#L27):
  `CREATE UNIQUE INDEX reserva_ativa_por_area_e_data ON reservas (area, data) WHERE cancelada = 0`.
- **Gravação sem conferência prévia.** [aurora/dados.py:154](aurora/dados.py#L154)
  `gravar_reserva` faz o `INSERT` direto, dentro de `BEGIN IMMEDIATE`. Se outra reserva ativa
  ocupa a área na data, o SQLite recusa a linha (`IntegrityError`) e a função devolve `None`.
- **Recusa normal.** `reservar_area` transforma o `None` em
  `{"status": "indisponivel", ...}` e a rota responde `200`. Vale também quando a confirmação foi
  aprovada: quem perde a disputa recebe a recusa, sem dados de quem venceu.
- **Código que nunca repete.** `id INTEGER PRIMARY KEY AUTOINCREMENT` e código `RSV-` + (10000 +
  id). O SQLite não reaproveita id com `AUTOINCREMENT`, a reserva cancelada continua no banco
  (coluna `cancelada`) e a restauração apaga linhas, não a tabela. Cinco dígitos não coincidem com
  os códigos iniciais de quatro.

## Como rodar

### Pré-requisitos

- Python 3.12 ou superior
- [uv](https://docs.astral.sh/uv/)
- Chave do Google AI Studio (https://aistudio.google.com/apikey)

Não há serviço externo para subir: o armazenamento é SQLite em `var/`, criado sozinho.

### Variáveis do `.env`

```bash
cp .env.example .env
```

| Variável | Para quê |
| --- | --- |
| `GOOGLE_API_KEY` | Chave do Google AI Studio |
| `GEMINI_MODEL` | Opcional. Modelo dos agentes; vazio usa `gemini-2.5-flash` |

### Instalar

```bash
uv sync
```

### Restaurar os dados

Volta reservas e visitantes ao conteúdo de `dados/`. As sessões são mantidas.

```bash
uv run python -m aurora.restaurar
```

Para apagar também as conversas (com a API parada):

```bash
uv run python -m aurora.restaurar --sessoes
```

### Subir a API

```bash
uv run uvicorn aurora.api:api --port 8000
```

A API responde em `http://localhost:8000`. Ctrl+C para parar; subir de novo com o mesmo comando
mantém sessões e dados.

### Rotas

| Rota | Resposta |
| --- | --- |
| `POST /sessoes` `{"apartamento": "101"}` | `201 {"session_id"}` |
| `POST /sessoes/{id}/mensagens` `{"texto": "..."}` | `200 {"resposta", "confirmacoes_pendentes"}` |
| `POST /sessoes/{id}/confirmacoes` `{"id", "confirmado"}` | `200` no mesmo formato, ou `409` |
| `GET /sessoes/{id}/eventos` | `200` lista dos eventos da sessão, em ordem |
| `GET /apartamentos/{n}/reservas` | `200 [{"codigo", "area", "data"}]` |
| `GET /apartamentos/{n}/visitantes` | `200 [{"nome", "data"}]` |

Sessão inexistente: `404`. Corpo inválido: `422`. Modelo indisponível sem nada executado: `503`.
Erros vêm como `{"detail": "..."}`.

### Conferir o fluxo do avaliador

O script abaixo percorre os passos 1 a 14 do enunciado por HTTP, reinicia a API no meio e faz as
disputas simultâneas. Ele **apaga `var/`**, precisa da porta 8000 livre e faz umas 65 chamadas ao
modelo. Um argumento opcional dá a pausa em segundos entre mensagens, para cotas apertadas.

```bash
uv run python scripts/fluxo_avaliador.py
```
