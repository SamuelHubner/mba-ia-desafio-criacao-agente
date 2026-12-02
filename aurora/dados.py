"""Armazenamento do condomínio em SQLite (`var/aurora.db`).

`dados/` é o estado inicial e nunca é escrito. Na primeira subida os arquivos
são copiados para o banco (carga inicial); dali em diante só o banco muda.
Voltar ao estado inicial é um comando separado: `python -m aurora.restaurar`.
"""

import json
import sqlite3
import unicodedata
from contextlib import contextmanager

from .config import BANCO_DADOS, DADOS

ESQUEMA = """
CREATE TABLE IF NOT EXISTS reservas (
    -- AUTOINCREMENT: o SQLite nunca reaproveita um id, nem de linha apagada.
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo      TEXT UNIQUE,
    apartamento TEXT NOT NULL,
    area        TEXT NOT NULL,
    data        TEXT NOT NULL,
    cancelada   INTEGER NOT NULL DEFAULT 0
);
-- Garantia 5: no máximo uma reserva ativa por área e data. Quem decide a
-- disputa é o banco, no instante do INSERT, e não uma consulta feita antes.
CREATE UNIQUE INDEX IF NOT EXISTS reserva_ativa_por_area_e_data
    ON reservas (area, data) WHERE cancelada = 0;
CREATE TABLE IF NOT EXISTS visitantes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    apartamento TEXT NOT NULL,
    nome        TEXT NOT NULL,
    data        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS confirmacoes_respondidas (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    confirmado  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    chave TEXT PRIMARY KEY,
    valor TEXT NOT NULL
);
"""

# Códigos novos saem de 10000 + id: cinco dígitos ou mais, então nunca
# coincidem com os códigos de quatro dígitos que vêm de dados/reservas.json.
BASE_CODIGO = 10000


@contextmanager
def transacao():
    """Conexão com uma transação de escrita; confirma ao sair, desfaz em erro."""
    con = sqlite3.connect(BANCO_DADOS, timeout=30, isolation_level=None)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def _ler(nome: str) -> list[dict]:
    return json.loads((DADOS / nome).read_text(encoding="utf-8"))


def _carregar(con: sqlite3.Connection) -> None:
    con.executemany(
        "INSERT INTO reservas (codigo, apartamento, area, data) VALUES (?,?,?,?)",
        [(r["codigo"], r["apartamento"], r["area"], r["data"]) for r in _ler("reservas.json")],
    )
    con.executemany(
        "INSERT INTO visitantes (apartamento, nome, data) VALUES (?,?,?)",
        [(v["apartamento"], v["nome"], v["data"]) for v in _ler("visitantes.json")],
    )
    con.execute("INSERT OR REPLACE INTO meta VALUES ('carga_inicial', datetime('now'))")


def preparar() -> None:
    """Cria o esquema e faz a carga inicial uma única vez.

    Idempotente: a marca em `meta` é gravada na mesma transação da carga, então
    subir a API de novo não traz de volta uma reserva cancelada nem duplica nada.
    """
    with transacao() as con:
        for comando in ESQUEMA.split(";"):
            if comando.strip():
                con.execute(comando)
        if not con.execute("SELECT 1 FROM meta WHERE chave = 'carga_inicial'").fetchone():
            _carregar(con)


def restaurar() -> None:
    """Volta reservas e visitantes ao conteúdo de `dados/`.

    As linhas são apagadas, não a tabela: a sequência de ids continua de onde
    estava, e os códigos gerados depois da restauração não repetem os de antes.
    """
    preparar()
    with transacao() as con:
        con.execute("DELETE FROM reservas")
        con.execute("DELETE FROM visitantes")
        _carregar(con)


# --- áreas (somente leitura, direto de dados/areas.json) ---------------------


def _normalizar(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return "-".join(sem_acento.lower().replace("_", " ").split())


def areas() -> dict[str, dict]:
    return {a["id"]: a for a in _ler("areas.json")}


def resolver_area(texto: str) -> str | None:
    """Devolve o id da área a partir do id, do nome ou de um começo sem ambiguidade."""
    alvo = _normalizar(texto or "")
    if not alvo:
        return None
    todas = areas()
    for id_area, area in todas.items():
        if alvo in (id_area, _normalizar(area["nome"])):
            return id_area
    candidatas = [i for i in todas if i.startswith(alvo)]
    return candidatas[0] if len(candidatas) == 1 else None


def taxa(id_area: str) -> float:
    return float(areas()[id_area]["taxa"])


# --- reservas ----------------------------------------------------------------


def data_ocupada(id_area: str, data: str) -> bool:
    """Só livre ou ocupada: quem reservou não sai daqui."""
    with transacao() as con:
        return bool(
            con.execute(
                "SELECT 1 FROM reservas WHERE area = ? AND data = ? AND cancelada = 0",
                (id_area, data),
            ).fetchone()
        )


def gravar_reserva(apartamento: str, id_area: str, data: str) -> str | None:
    """Grava a reserva e devolve o código, ou None se a data já está ocupada.

    Não há consulta antes do INSERT: se outra reserva ativa ocupa a área na
    data, o índice único recusa a linha e a transação é desfeita.
    """
    try:
        with transacao() as con:
            cursor = con.execute(
                "INSERT INTO reservas (apartamento, area, data) VALUES (?,?,?)",
                (apartamento, id_area, data),
            )
            codigo = f"RSV-{BASE_CODIGO + cursor.lastrowid}"
            con.execute(
                "UPDATE reservas SET codigo = ? WHERE id = ?", (codigo, cursor.lastrowid)
            )
        return codigo
    except sqlite3.IntegrityError:
        return None


def cancelar_reserva(apartamento: str, id_area: str, data: str) -> str | None:
    """Cancela a reserva ativa do apartamento e devolve o código, ou None.

    O apartamento faz parte do WHERE: reserva de outro apartamento não é
    encontrada. A linha fica no banco como cancelada, guardando o código.
    """
    with transacao() as con:
        linha = con.execute(
            "UPDATE reservas SET cancelada = 1"
            " WHERE apartamento = ? AND area = ? AND data = ? AND cancelada = 0"
            " RETURNING codigo",
            (apartamento, id_area, data),
        ).fetchone()
    return linha[0] if linha else None


def reservas_do_apartamento(apartamento: str) -> list[dict]:
    with transacao() as con:
        linhas = con.execute(
            "SELECT codigo, area, data FROM reservas"
            " WHERE apartamento = ? AND cancelada = 0 ORDER BY data, id",
            (apartamento,),
        ).fetchall()
    return [{"codigo": c, "area": a, "data": d} for c, a, d in linhas]


# --- visitantes --------------------------------------------------------------


def gravar_visitante(apartamento: str, nome: str, data: str) -> None:
    with transacao() as con:
        con.execute(
            "INSERT INTO visitantes (apartamento, nome, data) VALUES (?,?,?)",
            (apartamento, nome, data),
        )


def visitantes_do_apartamento(apartamento: str) -> list[dict]:
    with transacao() as con:
        linhas = con.execute(
            "SELECT nome, data FROM visitantes WHERE apartamento = ? ORDER BY data, id",
            (apartamento,),
        ).fetchall()
    return [{"nome": n, "data": d} for n, d in linhas]


# --- confirmações ------------------------------------------------------------


def registrar_resposta(confirmacao_id: str, session_id: str, confirmado: bool) -> bool:
    """Marca a confirmação como respondida. Devolve False se já estava.

    A chave primária torna a marcação atômica: de duas respostas para o mesmo
    id, só uma consegue inserir, e só essa segue para a execução.
    """
    try:
        with transacao() as con:
            con.execute(
                "INSERT INTO confirmacoes_respondidas (id, session_id, confirmado)"
                " VALUES (?,?,?)",
                (confirmacao_id, session_id, int(confirmado)),
            )
        return True
    except sqlite3.IntegrityError:
        return False
