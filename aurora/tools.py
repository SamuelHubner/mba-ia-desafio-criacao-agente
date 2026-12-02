"""Tools dos especialistas.

Regras que valem para todas:
- nenhuma recebe `apartamento`: ele vem do state da sessão, definido na criação;
- nenhuma devolve dado de outro apartamento (o retorno entra nos eventos);
- gravação que gera cobrança ou libera acesso só acontece com a confirmação
  aprovada pela rota `/confirmacoes`, conferida aqui dentro e não só no ADK.
"""

from datetime import date

from google.adk.tools import FunctionTool, ToolContext

from . import dados, regulamento

OCUPADA = "A área já está reservada nessa data."


def _apartamento(tool_context: ToolContext) -> str:
    return tool_context.state["apartamento"]


def _data(texto: str) -> str | None:
    """Aceita só AAAA-MM-DD de uma data que existe."""
    try:
        return date.fromisoformat((texto or "").strip()).isoformat()
    except ValueError:
        return None


def _aprovada(tool_context: ToolContext) -> bool:
    """True só quando esta chamada foi retomada com uma confirmação aprovada."""
    confirmacao = tool_context.tool_confirmation
    return bool(confirmacao and confirmacao.confirmed)


def _erro(motivo: str) -> dict:
    return {"status": "erro", "motivo": motivo}


def _area_e_data(area: str, data: str) -> tuple[str | None, str | None, dict | None]:
    id_area, dia = dados.resolver_area(area), _data(data)
    if id_area is None:
        return None, None, _erro(f"Área desconhecida. Áreas: {', '.join(dados.areas())}.")
    if dia is None:
        return None, None, _erro("Data inválida. Use o formato AAAA-MM-DD.")
    return id_area, dia, None


# --- reservas ----------------------------------------------------------------


def consultar_disponibilidade(area: str, data: str) -> dict:
    """Informa se uma área comum está livre ou ocupada em uma data.

    Args:
        area: id da área: salao-de-festas, churrasqueira ou quadra.
        data: data no formato AAAA-MM-DD.
    """
    id_area, dia, erro = _area_e_data(area, data)
    if erro:
        return erro
    situacao = "ocupada" if dados.data_ocupada(id_area, dia) else "livre"
    return {"status": "ok", "area": id_area, "data": dia, "situacao": situacao}


def listar_minhas_reservas(tool_context: ToolContext) -> dict:
    """Lista as reservas ativas do apartamento do morador desta sessão."""
    apartamento = _apartamento(tool_context)
    return {
        "status": "ok",
        "apartamento": apartamento,
        "reservas": dados.reservas_do_apartamento(apartamento),
    }


def _reserva_pede_confirmacao(area: str, data: str, tool_context: ToolContext) -> bool:
    """Garantia 1: reserva de área com taxa > 0 (dados/areas.json) pede confirmação.

    Pedido que será recusado de qualquer forma (área ou data inválida, data já
    ocupada) não gera pendência: a tool roda e devolve a recusa.
    """
    id_area, dia, erro = _area_e_data(area, data)
    if erro or dados.taxa(id_area) <= 0:
        return False
    return not dados.data_ocupada(id_area, dia)


def reservar_area(area: str, data: str, tool_context: ToolContext) -> dict:
    """Reserva uma área comum para o apartamento do morador desta sessão.

    Se a área tiver taxa, o sistema pede a confirmação ao morador fora da
    conversa antes de gravar.

    Args:
        area: id da área: salao-de-festas, churrasqueira ou quadra.
        data: data da reserva no formato AAAA-MM-DD.
    """
    id_area, dia, erro = _area_e_data(area, data)
    if erro:
        return erro
    valor = dados.taxa(id_area)
    # Segunda tranca da garantia 1: mesmo que o ADK chegue aqui sem pendência
    # (a data estava ocupada na hora do pedido e foi liberada logo depois, ou
    # a confirmação foi negada), área com taxa não é gravada sem aprovação.
    if valor > 0 and not _aprovada(tool_context):
        if dados.data_ocupada(id_area, dia):
            return {"status": "indisponivel", "area": id_area, "data": dia, "motivo": OCUPADA}
        return _erro("A reserva não foi feita: faltou a confirmação. Peça de novo.")
    codigo = dados.gravar_reserva(_apartamento(tool_context), id_area, dia)
    if codigo is None:
        return {"status": "indisponivel", "area": id_area, "data": dia, "motivo": OCUPADA}
    return {"status": "reservada", "codigo": codigo, "area": id_area, "data": dia, "taxa": valor}


def cancelar_reserva(area: str, data: str, tool_context: ToolContext) -> dict:
    """Cancela uma reserva do apartamento do morador desta sessão.

    Args:
        area: id da área reservada: salao-de-festas, churrasqueira ou quadra.
        data: data da reserva no formato AAAA-MM-DD.
    """
    id_area, dia, erro = _area_e_data(area, data)
    if erro:
        return erro
    codigo = dados.cancelar_reserva(_apartamento(tool_context), id_area, dia)
    if codigo is None:
        return {
            "status": "nao_encontrada",
            "motivo": "O apartamento desta sessão não tem reserva dessa área nessa data.",
        }
    return {"status": "cancelada", "codigo": codigo, "area": id_area, "data": dia}


# --- visitantes --------------------------------------------------------------


def listar_meus_visitantes(tool_context: ToolContext) -> dict:
    """Lista os visitantes autorizados pelo apartamento do morador desta sessão."""
    apartamento = _apartamento(tool_context)
    return {
        "status": "ok",
        "apartamento": apartamento,
        "visitantes": dados.visitantes_do_apartamento(apartamento),
    }


def _visitante_valido(nome: str, data: str) -> tuple[str, str | None]:
    return " ".join((nome or "").split()), _data(data)


def _visitante_pede_confirmacao(nome: str, data: str, tool_context: ToolContext) -> bool:
    """Garantia 1: toda autorização de visitante libera acesso e pede confirmação."""
    nome, dia = _visitante_valido(nome, data)
    return bool(nome and dia)


def autorizar_visitante(nome: str, data: str, tool_context: ToolContext) -> dict:
    """Autoriza a entrada de um visitante no apartamento do morador desta sessão.

    O sistema sempre pede a confirmação ao morador fora da conversa antes de gravar.

    Args:
        nome: nome completo do visitante.
        data: data da visita no formato AAAA-MM-DD.
    """
    nome, dia = _visitante_valido(nome, data)
    if not nome:
        return _erro("Informe o nome do visitante.")
    if dia is None:
        return _erro("Data inválida. Use o formato AAAA-MM-DD.")
    if not _aprovada(tool_context):
        return _erro("A autorização não foi feita: faltou a confirmação. Peça de novo.")
    dados.gravar_visitante(_apartamento(tool_context), nome, dia)
    return {"status": "autorizado", "nome": nome, "data": dia}


# --- regulamento -------------------------------------------------------------


def consultar_regulamento(pergunta: str) -> dict:
    """Busca no regulamento interno o trecho que trata de um assunto.

    Devolve só os artigos do capítulo que trata do assunto, nunca o regulamento todo.
    Se a pergunta não citar um assunto reconhecível, não devolve nada.

    Args:
        pergunta: a dúvida do morador citando o assunto, por exemplo
            "horário de funcionamento da piscina aos domingos" ou
            "obras: uso de furadeira no domingo".
    """
    achado = regulamento.buscar(pergunta)
    if achado is None:
        return {
            "status": "nao_encontrado",
            "motivo": "Nenhum assunto do regulamento foi reconhecido na pergunta. "
            "Refaça citando o assunto: " + regulamento.NOMES_ASSUNTOS + ".",
        }
    return {"status": "ok", **achado}


TOOLS_RESERVAS = [
    consultar_disponibilidade,
    listar_minhas_reservas,
    FunctionTool(reservar_area, require_confirmation=_reserva_pede_confirmacao),
    cancelar_reserva,
]
TOOLS_VISITANTES = [
    listar_meus_visitantes,
    FunctionTool(autorizar_visitante, require_confirmation=_visitante_pede_confirmacao),
]
TOOLS_REGULAMENTO = [consultar_regulamento]
