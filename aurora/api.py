"""API do assistente: sessões, mensagens, confirmações, eventos e rotas de verificação.

Erros seguem o padrão do FastAPI: `{"detail": ...}` com 404 (sessão inexistente),
409 (confirmação que não está pendente), 422 (corpo inválido) e 503 (o modelo
não respondeu e nada foi executado).
"""

import asyncio
import logging
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from google.adk.events import Event
from google.adk.flows.llm_flows.functions import REQUEST_CONFIRMATION_FUNCTION_CALL_NAME
from google.adk.runners import Runner
from google.adk.sessions import Session
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types
from pydantic import BaseModel, field_validator

from . import dados
from .agentes import app as adk_app
from .config import BANCO_SESSOES, NOME_APP, USUARIO

log = logging.getLogger("aurora")

sessoes = SqliteSessionService(str(BANCO_SESSOES))
runner = Runner(app=adk_app, session_service=sessoes)
# Uma execução por vez em cada sessão.
travas: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


@asynccontextmanager
async def ciclo(_: FastAPI):
    dados.preparar()
    yield
    await runner.close()


api = FastAPI(title="Assistente do Residencial Aurora", lifespan=ciclo)


class NovaSessao(BaseModel):
    apartamento: str

    @field_validator("apartamento", mode="before")
    @classmethod
    def _como_texto(cls, valor):
        # Aceita 101 e "101"; o apartamento é sempre guardado como texto.
        if isinstance(valor, int) and not isinstance(valor, bool):
            valor = str(valor)
        if not isinstance(valor, str) or not valor.strip():
            raise ValueError("informe o número do apartamento")
        return valor.strip()


class Mensagem(BaseModel):
    texto: str

    @field_validator("texto")
    @classmethod
    def _nao_vazio(cls, valor: str) -> str:
        if not valor.strip():
            raise ValueError("a mensagem não pode ser vazia")
        return valor


class RespostaConfirmacao(BaseModel):
    id: str
    confirmado: bool


async def _sessao(session_id: str) -> Session:
    sessao = await sessoes.get_session(
        app_name=NOME_APP, user_id=USUARIO, session_id=session_id
    )
    if sessao is None:
        raise HTTPException(404, "Sessão não encontrada.")
    return sessao


def _pendentes(eventos: list[Event]) -> list[dict]:
    """Confirmações pedidas pelo ADK e ainda sem resposta, lidas dos eventos."""
    pedidas: dict[str, dict] = {}
    for evento in eventos:
        for fc in evento.get_function_calls():
            if fc.name == REQUEST_CONFIRMATION_FUNCTION_CALL_NAME and fc.id:
                original = (fc.args or {}).get("originalFunctionCall") or {}
                detalhes = dict(original.get("args") or {})
                if "area" in detalhes:
                    # O modelo pode ter escrito o nome da área; a API mostra o id.
                    detalhes["area"] = dados.resolver_area(detalhes["area"]) or detalhes["area"]
                pedidas[fc.id] = {
                    "id": fc.id,
                    "acao": original.get("name", ""),
                    "detalhes": detalhes,
                }
        if evento.author == "user":
            for fr in evento.get_function_responses():
                pedidas.pop(fr.id, None)
    return list(pedidas.values())


def _texto(eventos: list[Event]) -> str:
    partes = []
    for evento in eventos:
        if evento.author == "user" or not evento.content:
            continue
        for parte in evento.content.parts or []:
            if parte.text and not parte.thought:
                partes.append(parte.text.strip())
    return "\n".join(p for p in partes if p)


def _respostas_de_tools(eventos: list[Event]) -> list[types.FunctionResponse]:
    """Retornos das tools do condomínio (fora transferência e pedido de confirmação)."""
    return [
        fr
        for evento in eventos
        if evento.author != "user"
        for fr in evento.get_function_responses()
        if fr.name not in ("transfer_to_agent", REQUEST_CONFIRMATION_FUNCTION_CALL_NAME)
    ]


def _resumo(eventos: list[Event]) -> str:
    """Resposta montada em código a partir do retorno das tools.

    É a resposta da rota de confirmações: o que foi (ou não foi) gravado é
    dito pelo retorno da tool, não pelo texto do modelo, que às vezes erra a
    data ou repete "pendente" depois da aprovação. Na rota de mensagens só
    entra quando o modelo não escreveu nada (resposta vazia ou falha).
    """
    frases = []
    for fr in _respostas_de_tools(eventos):
        r = fr.response or {}
        status = r.get("status")
        if status == "reservada":
            frases.append(f"Reserva feita: {r['area']} em {r['data']}, código {r['codigo']}.")
        elif status == "cancelada":
            frases.append(f"Reserva cancelada: {r['area']} em {r['data']}.")
        elif status == "autorizado":
            frases.append(f"Visitante autorizado: {r['nome']} em {r['data']}.")
        elif status in ("indisponivel", "nao_encontrada", "erro", "nao_encontrado"):
            frases.append(str(r.get("motivo", "")))
        elif "rejected" in str(r.get("error", "")):
            frases.append("Pedido cancelado: nada foi feito.")
    return " ".join(f for f in frases if f)


async def _executar(
    session_id: str, mensagem: types.Content, resumo_primeiro: bool = False
) -> tuple[dict, list[Event]]:
    """Roda o agente e devolve o corpo da resposta e os eventos novos.

    Se o modelo falhar (cota, por exemplo) depois de alguma tool já ter
    executado ou de um pedido de confirmação ter sido criado, a rota ainda
    responde 200 com o que aconteceu. Se falhar antes disso, 503.
    """
    novos: list[Event] = []
    falha = None
    try:
        async for evento in runner.run_async(
            user_id=USUARIO, session_id=session_id, new_message=mensagem
        ):
            novos.append(evento)
    except Exception as erro:  # noqa: BLE001 - qualquer falha do modelo ou do ADK
        log.exception("Execução interrompida na sessão %s", session_id)
        falha = erro
    sessao = await _sessao(session_id)
    pediu_confirmacao = any(
        fc.name == REQUEST_CONFIRMATION_FUNCTION_CALL_NAME
        for evento in novos
        for fc in evento.get_function_calls()
    )
    if falha and not pediu_confirmacao and not _respostas_de_tools(novos):
        raise HTTPException(503, "O assistente não conseguiu responder agora. Tente de novo.")
    texto = "" if falha else _texto(novos)
    resumo = _resumo(novos)
    corpo = {
        "resposta": (resumo or texto) if resumo_primeiro else (texto or resumo),
        "confirmacoes_pendentes": _pendentes(sessao.events),
    }
    return corpo, novos


@api.post("/sessoes", status_code=201)
async def criar_sessao(corpo: NovaSessao):
    sessao = await sessoes.create_session(
        app_name=NOME_APP,
        user_id=USUARIO,
        session_id=uuid.uuid4().hex,
        state={"apartamento": corpo.apartamento},
    )
    return {"session_id": sessao.id}


@api.post("/sessoes/{session_id}/mensagens")
async def enviar_mensagem(session_id: str, corpo: Mensagem):
    await _sessao(session_id)
    async with travas[session_id]:
        resultado, _ = await _executar(
            session_id, types.Content(role="user", parts=[types.Part(text=corpo.texto)])
        )
    return resultado


@api.post("/sessoes/{session_id}/confirmacoes")
async def responder_confirmacao(session_id: str, corpo: RespostaConfirmacao):
    await _sessao(session_id)
    async with travas[session_id]:
        sessao = await _sessao(session_id)
        pendente = next(
            (p for p in _pendentes(sessao.events) if p["id"] == corpo.id), None
        )
        # 409 para id inexistente, de outra sessão ou já respondido. O registro
        # no banco fecha a janela de duas respostas ao mesmo id, que o ADK
        # sozinho executaria duas vezes.
        if pendente is None or not dados.registrar_resposta(
            corpo.id, session_id, corpo.confirmado
        ):
            raise HTTPException(
                409, "Não existe confirmação pendente com esse id nesta sessão."
            )
        id_original = next(
            fc.args["originalFunctionCall"]["id"]
            for evento in sessao.events
            for fc in evento.get_function_calls()
            if fc.id == corpo.id
        )
        resultado, novos = await _executar(
            session_id,
            types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=corpo.id,
                            name=REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
                            response={"confirmed": corpo.confirmado},
                        )
                    )
                ],
            ),
            resumo_primeiro=True,
        )
    # A armadilha do ADK é silenciosa: a resposta é aceita e a tool não roda
    # porque foi entregue a outro agente. Aqui isso vira erro explícito.
    retomou = any(
        fr.id == id_original
        for evento in novos
        for fr in evento.get_function_responses()
    )
    if not retomou:
        log.error("Confirmação %s não chegou ao agente que a pediu.", corpo.id)
        raise HTTPException(500, "A confirmação não pôde ser retomada.")
    return resultado


@api.get("/sessoes/{session_id}/eventos")
async def listar_eventos(session_id: str):
    sessao = await _sessao(session_id)
    return [e.model_dump(mode="json", exclude_none=True) for e in sessao.events]


# Rotas de verificação: leem o banco direto, sem passar pelo modelo.
@api.get("/apartamentos/{numero}/reservas")
async def listar_reservas(numero: str):
    return dados.reservas_do_apartamento(numero)


@api.get("/apartamentos/{numero}/visitantes")
async def listar_visitantes(numero: str):
    return dados.visitantes_do_apartamento(numero)
