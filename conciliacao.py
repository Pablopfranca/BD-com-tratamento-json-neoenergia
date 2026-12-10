"""
Conciliacao entre a fatura em PDF (Modulo 1B) e a API Cosern (Modulo 1).

Regra do projeto: **o PDF e a fonte de verdade**. A API entra como conferencia.
Cada campo comparado gera uma linha em ``divergencia_pdf_api`` com severidade.

Divergencia conhecida e sistematica
-----------------------------------
``dadosDemanda.valorP/valorFP`` da API nao e a demanda medida: e a **faturada**,
que tem piso no contrato. Quando a medida do PDF e menor que o contrato, a API
devolve o proprio contrato. Isso e classificado como ``api_usou_contratada``,
nao como erro pontual de extracao.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any, Iterable

logger = logging.getLogger(__name__)

# Tolerancias por natureza do campo.
_TOL_ABS_KWH = 1.0      # kWh: arredondamento de fatura
_TOL_ABS_KW = 0.5       # kW
_TOL_ABS_REAIS = 0.05   # R$
_TOL_PCT = 0.01         # 1% cobre perda de transformacao ja aplicada nos dois lados

SEV_OK = "ok"
SEV_INFO = "info"
SEV_ALERTA = "alerta"
SEV_CRITICA = "critica"

_CAMPOS = (
    # (campo, coluna_pdf, coluna_api, tolerancia_absoluta, critico)
    ("consumo_ativa_p", "consumo_ativa_p", "consumo_ativa_p", _TOL_ABS_KWH, False),
    ("consumo_ativa_fp", "consumo_ativa_fp", "consumo_ativa_fp", _TOL_ABS_KWH, False),
    ("demanda_medida_p", "demanda_medida_p", "demanda_medida_p", _TOL_ABS_KW, True),
    ("demanda_medida_fp", "demanda_medida_fp", "demanda_medida_fp", _TOL_ABS_KW, True),
    ("demanda_contratada_p", "demanda_contratada_p", "demanda_contratada_p", _TOL_ABS_KW, False),
    ("demanda_contratada_fp", "demanda_contratada_fp", "demanda_contratada_fp", _TOL_ABS_KW, False),
    ("total_montante", "total_montante", "total_montante", _TOL_ABS_REAIS, False),
)

_SQL_PARES = """
SELECT
    p.codigo_uc,
    p.ano,
    p.mes,
    p.consumo_ativa_p        AS pdf_consumo_ativa_p,
    p.consumo_ativa_fp       AS pdf_consumo_ativa_fp,
    p.demanda_medida_p       AS pdf_demanda_medida_p,
    p.demanda_medida_fp      AS pdf_demanda_medida_fp,
    p.demanda_contratada_p   AS pdf_demanda_contratada_p,
    p.demanda_contratada_fp  AS pdf_demanda_contratada_fp,
    p.demanda_faturada_p     AS pdf_demanda_faturada_p,
    p.demanda_faturada_fp    AS pdf_demanda_faturada_fp,
    p.total_montante         AS pdf_total_montante,
    a.consumo_ativa_p        AS api_consumo_ativa_p,
    a.consumo_ativa_fp       AS api_consumo_ativa_fp,
    a.demanda_medida_p       AS api_demanda_medida_p,
    a.demanda_medida_fp      AS api_demanda_medida_fp,
    a.demanda_contratada_p   AS api_demanda_contratada_p,
    a.demanda_contratada_fp  AS api_demanda_contratada_fp,
    a.total_montante         AS api_total_montante
FROM consumo_pdf_mensal p
JOIN consumo_a_mensal a
  ON a.codigo_uc = p.codigo_uc
 AND a.ano = p.ano
 AND a.mes = p.mes
"""


def _quase_igual(pdf: float, api: float, tol_abs: float) -> bool:
    if abs(pdf - api) <= tol_abs:
        return True
    base = max(abs(pdf), abs(api))
    return base > 0 and abs(pdf - api) / base <= _TOL_PCT


def _classificar_demanda(
    campo: str,
    valor_pdf: float,
    valor_api: float,
    linha: Any,
) -> tuple[str, str]:
    """Distingue o padrao sistematico da API de uma divergencia real."""
    sufixo = "p" if campo.endswith("_p") else "fp"
    contratada = linha[f"pdf_demanda_contratada_{sufixo}"]
    faturada = linha[f"pdf_demanda_faturada_{sufixo}"]

    if contratada is not None and _quase_igual(valor_api, contratada, _TOL_ABS_KW):
        return SEV_CRITICA, "api_usou_contratada"

    if faturada is not None and _quase_igual(valor_api, faturada, _TOL_ABS_KW):
        return SEV_ALERTA, "api_usou_faturada"

    return SEV_ALERTA, "divergencia_demanda"


def _avaliar_linha(linha: Any) -> Iterable[tuple]:
    for campo, col_pdf, col_api, tol_abs, critico in _CAMPOS:
        valor_pdf = linha[f"pdf_{col_pdf}"]
        valor_api = linha[f"api_{col_api}"]

        if valor_pdf is None and valor_api is None:
            continue

        if valor_pdf is None or valor_api is None:
            faltante = "sem_valor_pdf" if valor_pdf is None else "sem_valor_api"
            yield (
                linha["codigo_uc"],
                linha["ano"],
                linha["mes"],
                campo,
                valor_pdf,
                valor_api,
                None,
                None,
                SEV_INFO,
                faltante,
            )
            continue

        diferenca = float(valor_pdf) - float(valor_api)
        base = max(abs(float(valor_pdf)), abs(float(valor_api)))
        diferenca_pct = (abs(diferenca) / base * 100) if base else 0.0

        if _quase_igual(float(valor_pdf), float(valor_api), tol_abs):
            severidade, motivo = SEV_OK, "confere"
        elif critico:
            severidade, motivo = _classificar_demanda(
                campo, float(valor_pdf), float(valor_api), linha
            )
        else:
            severidade, motivo = SEV_ALERTA, "valores_diferentes"

        yield (
            linha["codigo_uc"],
            linha["ano"],
            linha["mes"],
            campo,
            float(valor_pdf),
            float(valor_api),
            diferenca,
            diferenca_pct,
            severidade,
            motivo,
        )


def conciliar(con: sqlite3.Connection) -> dict[str, int]:
    """Recalcula divergencia_pdf_api comparando as duas origens."""
    con.execute("DELETE FROM divergencia_pdf_api")

    linhas = [
        registro
        for linha in con.execute(_SQL_PARES)
        for registro in _avaliar_linha(linha)
    ]

    if linhas:
        con.executemany(
            """
            INSERT OR REPLACE INTO divergencia_pdf_api (
                codigo_uc, ano, mes, campo, valor_pdf, valor_api,
                diferenca, diferenca_pct, severidade, motivo
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            linhas,
        )

    resumo = {sev: 0 for sev in (SEV_OK, SEV_INFO, SEV_ALERTA, SEV_CRITICA)}
    for linha in linhas:
        resumo[linha[8]] = resumo.get(linha[8], 0) + 1

    resumo["comparacoes"] = len(linhas)
    resumo["meses_conciliados"] = len({(l[0], l[1], l[2]) for l in linhas})
    logger.info("Conciliacao PDF x API: %s", resumo)
    return resumo


def resumo_uc(con: sqlite3.Connection, codigo_uc: str) -> dict[str, Any]:
    """Situacao da conciliacao de uma UC, para a API/front."""
    row = con.execute(
        """
        SELECT
            COUNT(*)                                                   AS comparacoes,
            SUM(CASE WHEN severidade = 'critica' THEN 1 ELSE 0 END)    AS criticas,
            SUM(CASE WHEN severidade = 'alerta'  THEN 1 ELSE 0 END)    AS alertas,
            SUM(CASE WHEN motivo = 'api_usou_contratada' THEN 1 ELSE 0 END) AS api_contratada
        FROM divergencia_pdf_api
        WHERE codigo_uc = ?
        """,
        (codigo_uc,),
    ).fetchone()

    meses_pdf = con.execute(
        "SELECT COUNT(*) AS n FROM consumo_pdf_mensal WHERE codigo_uc = ?",
        (codigo_uc,),
    ).fetchone()

    campos = [
        dict(r)
        for r in con.execute(
            """
            SELECT ano, mes, campo, valor_pdf, valor_api, diferenca,
                   diferenca_pct, severidade, motivo
            FROM divergencia_pdf_api
            WHERE codigo_uc = ? AND severidade <> 'ok'
            ORDER BY ano DESC, mes DESC, campo
            LIMIT 200
            """,
            (codigo_uc,),
        )
    ]

    return {
        "tem_pdf": bool(meses_pdf["n"]),
        "meses_pdf": int(meses_pdf["n"] or 0),
        "comparacoes": int(row["comparacoes"] or 0),
        "divergencias_criticas": int(row["criticas"] or 0),
        "divergencias_alerta": int(row["alertas"] or 0),
        "api_usou_contratada": int(row["api_contratada"] or 0),
        "divergencias": campos,
    }
