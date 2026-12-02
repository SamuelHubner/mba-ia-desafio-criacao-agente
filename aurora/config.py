"""Caminhos e configuração lidos do ambiente."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

# Estado inicial do condomínio: somente leitura.
DADOS = RAIZ / "dados"

# Estado mutável: fora do Git e fora de dados/.
VAR = RAIZ / "var"
VAR.mkdir(exist_ok=True)
BANCO_SESSOES = VAR / "sessoes.db"  # sessões e eventos do ADK
BANCO_DADOS = VAR / "aurora.db"  # dados do condomínio e confirmações respondidas

NOME_APP = "aurora"
# A API não tem autenticação: o morador é identificado pelo apartamento no state.
USUARIO = "morador"

# `or`: no .env.example a variável vem vazia, e vazio também significa o padrão.
MODELO = os.getenv("GEMINI_MODEL") or "gemini-2.5-flash"
