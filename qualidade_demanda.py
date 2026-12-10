"""
Heurísticas de qualidade para demanda medida (Grupo A).

A API Cosern/Neoenergia costuma devolver a demanda contratada no campo de
demanda medida quando o registro real não está disponível. Sinal típico:
mesma medida por 3+ meses seguidos e idêntica à contratada.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Iterable, Mapping, Sequence

_EPS = 1e-3
_MIN_STREAK = 3

_MES = tuple[str, int, int]  # codigo_uc, ano, mes


def _num(valor: object) -> float | None:
    if valor is None:
        return None
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def _iguais(a: float | None, b: float | None) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(a - b) <= _EPS


def _chave_medida(mp: float | None, mfp: float | None) -> tuple[float, float] | None:
    if mp is None and mfp is None:
        return None
    return (round(mp or 0.0, 3), round(mfp or 0.0, 3))


def medida_igual_contratada(
    mp: float | None,
    mfp: float | None,
    cp: float | None,
    cfp: float | None,
) -> bool:
    """True quando medida reproduz o contrato (padrão da API com dado errado)."""
    if not ((cp or 0) > 0 or (cfp or 0) > 0):
        return False
    if mp is None and mfp is None:
        return False
    return _iguais(mp, cp) and _iguais(mfp, cfp)


def meses_demanda_suspeita(
    linhas: Iterable[Mapping[str, object] | Sequence[object]],
) -> set[_MES]:
    """
    Marca meses em sequências de >= 3 competências com a mesma demanda medida
    em que medida == contratada (provável contrato no lugar da medida).
    """
    por_uc: dict[str, list[tuple[int, int, tuple[float, float] | None, bool]]] = defaultdict(list)

    for row in linhas:
        if isinstance(row, Mapping):
            codigo = str(row["codigo_uc"])
            ano = int(row["ano"])
            mes = int(row["mes"])
            mp = _num(row.get("demanda_medida_p"))
            mfp = _num(row.get("demanda_medida_fp"))
            cp = _num(row.get("demanda_contratada_p"))
            cfp = _num(row.get("demanda_contratada_fp"))
        else:
            codigo, ano, mes, mp, mfp, cp, cfp = row
            codigo = str(codigo)
            ano, mes = int(ano), int(mes)
            mp, mfp, cp, cfp = _num(mp), _num(mfp), _num(cp), _num(cfp)

        chave = _chave_medida(mp, mfp)
        como_contrato = medida_igual_contratada(mp, mfp, cp, cfp)
        por_uc[codigo].append((ano, mes, chave, como_contrato))

    suspeitos: set[_MES] = set()

    for codigo, meses in por_uc.items():
        meses.sort(key=lambda x: (x[0], x[1]))
        inicio = 0
        for i in range(1, len(meses) + 1):
            quebra = i == len(meses)
            if not quebra:
                chave_ant = meses[i - 1][2]
                chave_atual = meses[i][2]
                if chave_ant is None or chave_atual is None or chave_ant != chave_atual:
                    quebra = True

            if not quebra:
                continue

            bloco = meses[inicio:i]
            if len(bloco) >= _MIN_STREAK and all(item[3] for item in bloco):
                for ano, mes, _, _ in bloco:
                    suspeitos.add((codigo, ano, mes))
            inicio = i

    return suspeitos


def atualizar_demanda_suspeita(con: sqlite3.Connection) -> int:
    """Recalcula demanda_medida_suspeita em consumo_a_mensal."""
    linhas = con.execute(
        """
        SELECT codigo_uc, ano, mes,
               demanda_medida_p, demanda_medida_fp,
               demanda_contratada_p, demanda_contratada_fp
        FROM consumo_a_mensal
        ORDER BY codigo_uc, ano, mes
        """
    ).fetchall()

    suspeitos = meses_demanda_suspeita(linhas)
    con.execute("UPDATE consumo_a_mensal SET demanda_medida_suspeita = 0")
    if suspeitos:
        con.executemany(
            """
            UPDATE consumo_a_mensal
            SET demanda_medida_suspeita = 1
            WHERE codigo_uc = ? AND ano = ? AND mes = ?
            """,
            list(suspeitos),
        )
    return len(suspeitos)


def resumo_uc_suspeita(con: sqlite3.Connection, codigo_uc: str) -> dict[str, int | bool]:
    row = con.execute(
        """
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN demanda_medida_suspeita = 1 THEN 1 ELSE 0 END) AS suspeitos
        FROM consumo_a_mensal
        WHERE codigo_uc = ?
          AND (demanda_medida_p IS NOT NULL OR demanda_medida_fp IS NOT NULL)
        """,
        (codigo_uc,),
    ).fetchone()
    total = int(row["total"] or 0)
    suspeitos = int(row["suspeitos"] or 0)
    recente = con.execute(
        """
        SELECT demanda_medida_suspeita
        FROM consumo_a_mensal
        WHERE codigo_uc = ?
          AND (demanda_medida_p IS NOT NULL OR demanda_medida_fp IS NOT NULL)
        ORDER BY ano DESC, mes DESC
        LIMIT 1
        """,
        (codigo_uc,),
    ).fetchone()
    return {
        "demanda_medida_suspeita": bool(suspeitos and recente and recente["demanda_medida_suspeita"]),
        "meses_demanda_suspeita": suspeitos,
        "meses_com_demanda": total,
    }
