"""Busca no regulamento (`dados/regulamento.md`), sem modelo e sem índice externo.

O texto tem 44 KB em 14 capítulos. A busca escolhe UM capítulo, o que melhor
casa com a pergunta, e devolve só os artigos mais relevantes dele. Assim o que
entra nos eventos da sessão é um trecho curto e de um único assunto.

Um capítulo só é candidato se a pergunta citar o assunto dele: uma palavra do
título ou do vocabulário em ASSUNTOS. Palavras soltas do corpo ("domingo",
"hora", "limite") não bastam, porque aparecem em capítulos sem relação com a
dúvida; nesse caso a busca não devolve nada, em vez de devolver um palpite.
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
    "regulamento condominio residencial aurora regra regras diz fala artigo capitulo ate "
    # Palavras de título que não identificam assunto nenhum.
    "morador moradores disposicoes gerais finais boa"
    .split()
)

# Vocabulário do morador para cada capítulo (na ordem do regulamento), além das
# palavras do título. É o que torna o capítulo candidato; ver `buscar`.
ASSUNTOS = [
    "sindico administradora administracao locatario inquilino temporada airbnb comercio",
    "boleto taxa inadimplencia fachada janela varanda toldo antena assembleia",
    "barulho som musica volume vizinho instrumento gritaria",
    "nadar banho boia sunga biquini exame",
    "musculacao esteira personal malhar ginastica brinquedo",
    "churrasco aniversario evento decoracao futebol",
    "porteiro encomenda entrega entregador delivery correio camera chave incendio extintor",
    "animal cachorro cao caes gato pet latido coleira",
    "mudar caminhao frete icamento",
    "reformar furadeira martelo marreta pedreiro entulho quebrar parede pintura engenheiro arquiteto",
    "carro moto motocicleta vaga estacionar estacionamento bicicleta bicicletario carregador",
    "residuo lixeira descarte descartar reciclavel reciclaveis pilha oleo",
    "multa advertencia punicao recurso reincidencia notificacao",
    "vigencia vigor quorum alteracao",
]

# Palavra do morador -> palavras que o regulamento usa. Entra na consulta para
# a escolha dos artigos (o Art. 70 fala em "ruído", não em "furadeira").
EQUIVALENTES = {
    "furadeira": "ruido",
    "martelo": "ruido",
    "marreta": "ruido",
    "barulho": "ruido",
    "cachorro": "caes animal",
    "gato": "animal",
    "pet": "animal",
    "carro": "veiculo",
    "moto": "motocicleta",
    "delivery": "entrega encomenda",
    "correio": "encomenda",
    "churrasco": "churrasqueira",
    "inquilino": "locatario",
    "lixo": "residuo",
}

PESO_ASSUNTO = 3.0

# Dica devolvida quando nada é reconhecido (nomes curtos, não títulos de capítulo).
NOMES_ASSUNTOS = (
    "piscina, academia, playground, salão de festas, churrasqueira, quadra, silêncio, "
    "portaria, animais, mudanças, obras, garagem, lixo, multas"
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
    for i, bloco in enumerate(re.split(r"^## ", texto, flags=re.M)[1:]):
        titulo, _, corpo = bloco.partition("\n")
        extra = ASSUNTOS[i] if i < len(ASSUNTOS) else ""
        artigos = [a.strip() for a in re.split(r"^(?=\*\*Art\. )", corpo, flags=re.M) if a.strip()]
        capitulos.append(
            {
                "titulo": titulo.strip(),
                "assunto": set(_termos(titulo.split(":", 1)[-1] + " " + extra)),
                "termos": _termos(corpo),
                "artigos": [{"texto": a, "termos": _termos(a)} for a in artigos],
            }
        )
    return capitulos


def _raridade(termo: str, documentos: list[list[str]]) -> float:
    com_termo = sum(1 for d in documentos if termo in d)
    return math.log(1 + len(documentos) / com_termo) if com_termo else 0.0


def buscar(pergunta: str) -> dict | None:
    """Devolve {"capitulo", "trechos"} do capítulo de que a pergunta trata, ou None."""
    consulta = set(_termos(pergunta))
    for termo in list(consulta):
        consulta.update(_termos(EQUIVALENTES.get(termo, "")))
    capitulos = _capitulos()

    # Só concorre o capítulo cujo assunto foi citado.
    candidatos = [c for c in capitulos if consulta & c["assunto"]]
    if not candidatos:
        return None

    corpos = [c["termos"] for c in capitulos]

    def nota_capitulo(capitulo: dict) -> float:
        return sum(
            PESO_ASSUNTO * (t in capitulo["assunto"])
            + _raridade(t, corpos) * math.log1p(capitulo["termos"].count(t))
            for t in consulta
        )

    melhor = max(candidatos, key=nota_capitulo)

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
        # O assunto casou, mas nenhum artigo em particular: devolve o começo do capítulo.
        trechos = [(0, melhor["artigos"][0]["texto"])]
    return {"capitulo": melhor["titulo"], "trechos": [t for _, t in sorted(trechos)]}
