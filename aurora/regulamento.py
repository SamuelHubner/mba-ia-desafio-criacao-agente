"""Busca no regulamento (`dados/regulamento.md`), sem modelo e sem índice externo.

O texto tem 44 KB em 14 capítulos. A busca escolhe UM capítulo, o que melhor
casa com a pergunta, e devolve só os artigos mais relevantes dele. Assim o que
entra nos eventos da sessão é um trecho curto e de um único assunto.
"""

import math
import re
import unicodedata
from functools import lru_cache

from .config import DADOS

MAX_ARTIGOS = 3
MAX_CARACTERES = 2500

VAZIAS = set(
    "a ao aos as com como da das de do dos e em entre essa esse esta este eu ha isso ja mais "
    "mas me meu minha na nas no nos num numa o os ou para pela pelo por posso pode podem qual "
    "quais quando quanto quantos quantas que quem se sem ser seu sua sao sobre tem ter um uma "
    "regulamento condominio residencial aurora regra regras diz fala artigo capitulo ate"
    .split()
)


def _termos(texto: str) -> list[str]:
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    termos = []
    for palavra in re.findall(r"[a-z0-9]+", sem_acento):
        if palavra in VAZIAS or len(palavra) < 3:
            continue
        # Plural simples: "domingos" e "domingo" contam como o mesmo termo.
        termos.append(palavra[:-1] if palavra.endswith("s") and len(palavra) > 3 else palavra)
    return termos


@lru_cache(maxsize=1)
def _capitulos() -> list[dict]:
    texto = (DADOS / "regulamento.md").read_text(encoding="utf-8")
    capitulos = []
    for bloco in re.split(r"^## ", texto, flags=re.M)[1:]:
        titulo, _, corpo = bloco.partition("\n")
        artigos = [a.strip() for a in re.split(r"^(?=\*\*Art\. )", corpo, flags=re.M) if a.strip()]
        capitulos.append(
            {
                "titulo": titulo.strip(),
                "termos_titulo": set(_termos(titulo.split(":", 1)[-1])),
                "termos": _termos(corpo),
                "artigos": [{"texto": a, "termos": _termos(a)} for a in artigos],
            }
        )
    return capitulos


def _raridade(termo: str, documentos: list[list[str]]) -> float:
    com_termo = sum(1 for d in documentos if termo in d)
    return math.log(1 + len(documentos) / com_termo) if com_termo else 0.0


def buscar(pergunta: str) -> dict | None:
    """Devolve {"capitulo", "trechos"} do capítulo mais relevante, ou None."""
    consulta = set(_termos(pergunta))
    capitulos = _capitulos()
    if not consulta:
        return None

    corpos = [c["termos"] for c in capitulos]

    def nota_capitulo(capitulo: dict) -> float:
        return sum(
            _raridade(t, corpos)
            * (4 * (t in capitulo["termos_titulo"]) + math.log1p(capitulo["termos"].count(t)))
            for t in consulta
        )

    melhor = max(capitulos, key=nota_capitulo)
    if nota_capitulo(melhor) <= 0:
        return None

    textos = [a["termos"] for a in melhor["artigos"]]
    notas = [
        sum(_raridade(t, textos) * math.log1p(a["termos"].count(t)) for t in consulta)
        for a in melhor["artigos"]
    ]
    trechos, tamanho = [], 0
    for i in sorted(range(len(notas)), key=lambda i: -notas[i])[:MAX_ARTIGOS]:
        artigo = melhor["artigos"][i]["texto"]
        if notas[i] <= 0 or (trechos and tamanho + len(artigo) > MAX_CARACTERES):
            continue
        trechos.append((i, artigo))
        tamanho += len(artigo)
    if not trechos:
        # O título casou, mas nenhum artigo em particular: devolve o começo do capítulo.
        trechos = [(0, melhor["artigos"][0]["texto"])]
    return {"capitulo": melhor["titulo"], "trechos": [t for _, t in sorted(trechos)]}
