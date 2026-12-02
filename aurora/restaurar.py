"""Restaura reservas e visitantes ao estado de `dados/`.

uso: uv run python -m aurora.restaurar            (mantém as sessões)
     uv run python -m aurora.restaurar --sessoes  (apaga também as conversas;
                                                   rode com a API parada)
"""

import sys

from . import dados
from .config import BANCO_SESSOES


def main() -> None:
    dados.restaurar()
    print("Reservas e visitantes restaurados a partir de dados/.")
    if "--sessoes" in sys.argv[1:]:
        for sufixo in ("", "-wal", "-shm"):
            BANCO_SESSOES.with_name(BANCO_SESSOES.name + sufixo).unlink(missing_ok=True)
        with dados.transacao() as con:
            con.execute("DELETE FROM confirmacoes_respondidas")
        print("Sessões apagadas.")


if __name__ == "__main__":
    main()
