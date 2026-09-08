"""Conexao SQLite: pragmas, schema, rebuild."""

from __future__ import annotations

import sqlite3
from pathlib import Path

_SCHEMA = Path(__file__).resolve().parent / "schema.sql"


def conectar(caminho: Path) -> sqlite3.Connection:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(caminho))
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA synchronous = NORMAL")
    con.execute("PRAGMA temp_store = MEMORY")
    con.execute("PRAGMA busy_timeout = 5000")
    con.execute("PRAGMA cache_size = -80000")
    con.execute("PRAGMA mmap_size = 268435456")
    con.row_factory = sqlite3.Row
    return con


def aplicar_schema(con: sqlite3.Connection) -> None:
    con.executescript(_SCHEMA.read_text(encoding="utf-8"))


def reconstruir(con: sqlite3.Connection) -> None:
    con.execute("PRAGMA foreign_keys = OFF")
    tabelas = [
        "carga_execucao",
        "consumo_a_mensal",
        "consumo_a_resumo",
        "consumo_b",
        "consumo_b_resumo",
        "fatura",
        "fatura_entrega",
        "uc_cadastro",
        "uc",
        "conta_coletiva",
    ]
    for nome in tabelas:
        con.execute(f"DROP TABLE IF EXISTS {nome}")
    con.execute("DROP VIEW IF EXISTS v_fatura")
    con.execute("DROP VIEW IF EXISTS v_consumo_mensal")
    con.execute("DROP VIEW IF EXISTS v_uc")
    con.execute("PRAGMA foreign_keys = ON")
    aplicar_schema(con)


def garantir_uc(con: sqlite3.Connection, codigo_uc: str) -> None:
    """Insere esboco se o JSON de detalhe chegar sem a UC na listagem."""
    con.execute(
        "INSERT OR IGNORE INTO uc (codigo_uc) VALUES (?)",
        (codigo_uc,),
    )
