"""Conexao SQLite: pragmas, schema, rebuild."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .demanda_contratada_inferencia import recalcular_inferencia_pdf
from .uc_nome import _digitos_uc, nome_local_invalido, parece_numero_uc_aneel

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
    migrar_schema(con)


def migrar_schema(con: sqlite3.Connection) -> None:
    """ALTERs incrementais para bancos já existentes."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(consumo_a_mensal)")}
    if cols and "demanda_medida_suspeita" not in cols:
        con.execute(
            """
            ALTER TABLE consumo_a_mensal
            ADD COLUMN demanda_medida_suspeita INTEGER NOT NULL DEFAULT 0
            """
        )
    cols_col = {r[1] for r in con.execute("PRAGMA table_info(conta_coletiva)")}
    if cols_col and "nome_apelido" not in cols_col:
        con.execute("ALTER TABLE conta_coletiva ADD COLUMN nome_apelido TEXT")
    cols_pdf = {r[1] for r in con.execute("PRAGMA table_info(consumo_pdf_mensal)")}
    if cols_pdf:
        for coluna, tipo in (
            ("demanda_contratada_inferida_p", "REAL"),
            ("demanda_contratada_inferida_fp", "REAL"),
            ("demanda_contratada_metodo", "TEXT"),
            ("demanda_ultrapassagem_p", "REAL"),
            ("demanda_ultrapassagem_fp", "REAL"),
        ):
            if coluna not in cols_pdf:
                con.execute(f"ALTER TABLE consumo_pdf_mensal ADD COLUMN {coluna} {tipo}")
    cols_resumo = {r[1] for r in con.execute("PRAGMA table_info(consumo_pdf_resumo)")}
    if cols_resumo and "codigo_cliente" not in cols_resumo:
        con.execute("ALTER TABLE consumo_pdf_resumo ADD COLUMN codigo_cliente TEXT")
    cols_uc = {r[1] for r in con.execute("PRAGMA table_info(uc)")}
    if cols_uc:
        if "nome_unidade" in cols_uc and "nome_apelido" not in cols_uc:
            con.execute("ALTER TABLE uc RENAME COLUMN nome_unidade TO nome_apelido")
            cols_uc.add("nome_apelido")
            cols_uc.discard("nome_unidade")
        if "nome_apelido" not in cols_uc:
            con.execute("ALTER TABLE uc ADD COLUMN nome_apelido TEXT")
        if con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='consumo_pdf_resumo'"
        ).fetchone():
            # Apelido só quando o usuário editou (diferente do nome vindo do PDF).
            con.execute(
                """
                UPDATE uc SET nome_apelido = NULL
                WHERE nome_apelido IS NOT NULL
                  AND TRIM(nome_apelido) <> ''
                  AND nome_apelido = (
                      SELECT r.nome_local FROM consumo_pdf_resumo r
                      WHERE r.codigo_uc = uc.codigo_uc
                  )
                """
            )
    _recriar_view_consumo_mensal(con)
    _recriar_view_consumo_a_efetivo(con)
    if con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='uc'"
    ).fetchone():
        _recriar_view_uc(con)
        _corrigir_dados_uc(con)


def _recriar_view_consumo_mensal(con: sqlite3.Connection) -> None:
    con.execute("DROP VIEW IF EXISTS v_consumo_mensal")
    con.execute(
        """
        CREATE VIEW v_consumo_mensal AS
        SELECT
            b.codigo_uc,
            'B' AS origem,
            b.ano,
            b.mes,
            SUM(b.consumo_kwh) AS energia_kwh,
            NULL AS energia_ponta_kwh,
            NULL AS energia_fp_kwh,
            NULL AS demanda_medida_p,
            NULL AS demanda_medida_fp,
            SUM(b.valor_fatura) AS valor
        FROM consumo_b b
        GROUP BY b.codigo_uc, b.ano, b.mes
        UNION ALL
        SELECT
            m.codigo_uc,
            CASE WHEN u.classe_tarifaria = 'B_OPTANTE' THEN 'B_OPTANTE' ELSE 'A' END AS origem,
            m.ano,
            m.mes,
            COALESCE(m.consumo_ativa_p, 0) + COALESCE(m.consumo_ativa_fp, 0) AS energia_kwh,
            m.consumo_ativa_p,
            m.consumo_ativa_fp,
            m.demanda_medida_p,
            m.demanda_medida_fp,
            m.total_montante
        FROM consumo_a_mensal m
        JOIN uc u ON u.codigo_uc = m.codigo_uc
        UNION ALL
        SELECT
            p.codigo_uc,
            CASE
                WHEN u.classe_tarifaria = 'B_OPTANTE' THEN 'B_OPTANTE'
                WHEN u.classe_tarifaria = 'A' OR u.historico_via_grupo_a = 1 THEN 'A'
                ELSE 'B'
            END AS origem,
            p.ano,
            p.mes,
            COALESCE(p.consumo_ativa_p, 0) + COALESCE(p.consumo_ativa_fp, 0) AS energia_kwh,
            p.consumo_ativa_p,
            p.consumo_ativa_fp,
            COALESCE(
                p.demanda_faturada_p,
                CASE
                    WHEN UPPER(COALESCE(p.modalidade, '')) = 'VERDE'
                     AND p.demanda_faturada_fp IS NOT NULL
                    THEN p.demanda_faturada_fp
                END,
                p.demanda_medida_p
            ) AS demanda_medida_p,
            COALESCE(p.demanda_faturada_fp, p.demanda_medida_fp) AS demanda_medida_fp,
            p.total_montante AS valor
        FROM consumo_pdf_mensal p
        JOIN uc u ON u.codigo_uc = p.codigo_uc
        WHERE NOT EXISTS (
            SELECT 1 FROM consumo_a_mensal a
            WHERE a.codigo_uc = p.codigo_uc AND a.ano = p.ano AND a.mes = p.mes
        )
        AND NOT EXISTS (
            SELECT 1 FROM consumo_b b
            WHERE b.codigo_uc = p.codigo_uc AND b.ano = p.ano AND b.mes = p.mes
        )
        """
    )


def _recriar_view_uc(con: sqlite3.Connection) -> None:
    con.execute("DROP VIEW IF EXISTS v_uc")
    con.execute(
        """
        CREATE VIEW v_uc AS
        SELECT
            u.codigo_uc,
            u.status,
            u.grupo_tensao,
            u.b_optante,
            u.classe_tarifaria,
            CASE WHEN u.classe_tarifaria = 'A' THEN 'A' ELSE 'B' END AS familia_tarifaria,
            u.historico_via_grupo_a,
            u.uc_coletiva,
            u.nome_cliente,
            u.nome_apelido,
            u.contrato,
            u.instalacao,
            u.medidor,
            u.codigo_uc_aneel,
            c.fase,
            c.situacao_codigo,
            c.situacao_descricao,
            c.data_ligacao,
            c.irrigacao,
            c.fotovoltaico,
            c.tarifa_branca,
            c.grande_cliente,
            c.micro_mini_geracao,
            c.carga_instalada,
            c.cliente_documento,
            COALESCE(c.end_municipio, u.end_municipio) AS municipio,
            COALESCE(c.end_uf, u.end_uf) AS uf,
            r.categoria,
            r.sub_grupo,
            r.tensao,
            r.modalidade_uc,
            r.dem_sugerida_ponta,
            r.dem_sugerida_fp,
            b.media_mensal_kwh
        FROM uc u
        LEFT JOIN uc_cadastro c ON c.codigo_uc = u.codigo_uc
        LEFT JOIN consumo_a_resumo r ON r.codigo_uc = u.codigo_uc
        LEFT JOIN consumo_b_resumo b ON b.codigo_uc = u.codigo_uc
        """
    )


def _recriar_view_consumo_a_efetivo(con: sqlite3.Connection) -> None:
    """Atualiza a view quando a definicao no schema mudar."""
    con.execute("DROP VIEW IF EXISTS v_consumo_a_efetivo")
    con.execute(
        """
        CREATE VIEW v_consumo_a_efetivo AS
        SELECT
            COALESCE(p.codigo_uc, a.codigo_uc)              AS codigo_uc,
            COALESCE(p.ano, a.ano)                          AS ano,
            COALESCE(p.mes, a.mes)                          AS mes,
            CASE WHEN p.codigo_uc IS NOT NULL THEN 'PDF' ELSE 'API' END AS fonte,
            COALESCE(p.consumo_ativa_p,  a.consumo_ativa_p)  AS consumo_ativa_p,
            COALESCE(p.consumo_ativa_fp, a.consumo_ativa_fp) AS consumo_ativa_fp,
            COALESCE(
                p.demanda_faturada_p,
                CASE WHEN UPPER(COALESCE(p.modalidade, '')) = 'VERDE'
                      AND p.demanda_faturada_fp IS NOT NULL
                     THEN p.demanda_faturada_fp END,
                p.demanda_medida_p,
                a.demanda_medida_p
            ) AS demanda_medida_p,
            COALESCE(
                p.demanda_faturada_fp, p.demanda_medida_fp, a.demanda_medida_fp
            ) AS demanda_medida_fp,
            CASE
                WHEN p.demanda_faturada_p IS NOT NULL
                  OR p.demanda_faturada_fp IS NOT NULL
                  OR p.demanda_medida_p IS NOT NULL
                  OR p.demanda_medida_fp IS NOT NULL
                THEN 'PDF'
                ELSE 'API'
            END AS fonte_demanda,
            COALESCE(p.demanda_contratada_p,  a.demanda_contratada_p)  AS demanda_contratada_p,
            COALESCE(p.demanda_contratada_fp, a.demanda_contratada_fp) AS demanda_contratada_fp,
            p.demanda_contratada_inferida_p   AS demanda_contratada_inferida_p,
            p.demanda_contratada_inferida_fp  AS demanda_contratada_inferida_fp,
            p.demanda_contratada_metodo       AS demanda_contratada_metodo,
            p.demanda_faturada_p,
            p.demanda_faturada_fp,
            COALESCE(p.total_montante, a.total_montante)     AS total_montante,
            COALESCE(a.demanda_medida_suspeita, 0)           AS demanda_medida_suspeita,
            (
                SELECT COUNT(*)
                FROM divergencia_pdf_api d
                WHERE d.codigo_uc = COALESCE(p.codigo_uc, a.codigo_uc)
                  AND d.ano = COALESCE(p.ano, a.ano)
                  AND d.mes = COALESCE(p.mes, a.mes)
                  AND d.severidade <> 'ok'
            ) AS n_divergencias
        FROM consumo_pdf_mensal p
        FULL OUTER JOIN consumo_a_mensal a
            ON a.codigo_uc = p.codigo_uc
           AND a.ano = p.ano
           AND a.mes = p.mes
        """
    )


def reconstruir(con: sqlite3.Connection) -> None:
    con.execute("PRAGMA foreign_keys = OFF")
    tabelas = [
        "carga_execucao",
        "divergencia_pdf_api",
        "fatura_pdf",
        "consumo_pdf_mensal",
        "consumo_pdf_resumo",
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
    con.execute("DROP VIEW IF EXISTS v_consumo_a_efetivo")
    con.execute("DROP VIEW IF EXISTS v_consumo_mensal")
    con.execute("DROP VIEW IF EXISTS v_uc")
    con.execute("PRAGMA foreign_keys = ON")
    aplicar_schema(con)


def _corrigir_dados_uc(con: sqlite3.Connection) -> None:
    """Correções pontuais em bancos já carregados (classe, nomes PDF, número UC)."""
    con.execute(
        """
        UPDATE uc
        SET classe_tarifaria = 'A'
        WHERE UPPER(TRIM(COALESCE(grupo_tensao, ''))) = 'A'
          AND classe_tarifaria <> 'A'
        """
    )
    if not con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='consumo_pdf_resumo'"
    ).fetchone():
        return
    for row in con.execute(
        "SELECT codigo_uc, nome_local FROM consumo_pdf_resumo WHERE nome_local IS NOT NULL"
    ):
        if nome_local_invalido(row["nome_local"]):
            con.execute(
                "UPDATE consumo_pdf_resumo SET nome_local = NULL WHERE codigo_uc = ?",
                (row["codigo_uc"],),
            )
    for row in con.execute(
        """
        SELECT r.codigo_uc, r.numero_uc, u.codigo_uc_aneel
        FROM consumo_pdf_resumo r
        JOIN uc u ON u.codigo_uc = r.codigo_uc
        """
    ):
        aneel = _digitos_uc(row["codigo_uc_aneel"])
        atual = _digitos_uc(row["numero_uc"])
        if parece_numero_uc_aneel(aneel) and not parece_numero_uc_aneel(atual):
            con.execute(
                "UPDATE consumo_pdf_resumo SET numero_uc = ? WHERE codigo_uc = ?",
                (aneel, row["codigo_uc"]),
            )
    recalcular_inferencia_pdf(con)


def garantir_uc(con: sqlite3.Connection, codigo_uc: str) -> None:
    """Insere esboco se o JSON de detalhe chegar sem a UC na listagem."""
    con.execute(
        "INSERT OR IGNORE INTO uc (codigo_uc) VALUES (?)",
        (codigo_uc,),
    )
