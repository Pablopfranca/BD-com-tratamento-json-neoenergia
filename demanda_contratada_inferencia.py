"""Demanda contratada inferida (kW) para meses sem contrato informado na fatura.

Os valores extraídos do PDF (``demanda_contratada_p/fp``) nunca são alterados.
A inferência é gravada em colunas separadas:

* ``demanda_contratada_inferida_p`` / ``demanda_contratada_inferida_fp``
* ``demanda_contratada_metodo`` (verificações que sustentaram o valor)

Verificações:

* ``SOMA``          demanda ativa + ativa-lim, quando NÃO há ultrapassagem
* ``ULTRAPASSAGEM`` demanda ativa - demanda ativa ultrapassagem, quando ultrapassagem > 0
* ``VIZINHOS``      contrato real do mês anterior e do seguinte (meses consecutivos) são iguais

Regras de decisão:

* sem vizinhos: a fórmula da fatura (SOMA ou ULTRAPASSAGEM) sozinha basta;
* dois vizinhos iguais: o valor deles vale; se a fórmula estiver perto, o método é ``+VIZINHOS``;
* só um vizinho: a fórmula precisa estar perto dele (diferença relativa até 5%), e então vale o
  valor do vizinho; senão nada é inferido;
* vizinhos diferentes entre si, ou fórmula que contradiz os vizinhos: nada é inferido.

Sem dado de fatura (sem ativa-lim e sem ultrapassagem) e sem dois vizinhos iguais não há inferência.

Grupo A Verde tem um único contrato: a inferência usa só o posto FP.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Any, Mapping, Sequence

_EPS = 0.01  # kW: diferença desprezível entre valores
TOLERANCIA_PROXIMO = 0.05  # diferença relativa considerada pequena entre fórmula e vizinho


def _num(valor: Any) -> float | None:
    if valor is None:
        return None
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def _iguais(a: float, b: float) -> bool:
    return abs(a - b) <= _EPS


def modalidade_verde(modalidade: Any) -> bool:
    return "VERDE" in str(modalidade or "").upper()


def _ordinal(mes: Mapping[str, Any]) -> int:
    return int(mes["ano"]) * 12 + int(mes["mes"])


def _contrato_real(mes: Mapping[str, Any], posto: str, verde: bool) -> float | None:
    """Contrato extraído do PDF. No Verde, o contrato único fica em FP (P costuma repetir FP)."""
    if verde:
        valor_fp = _num(mes.get("contratada_fp"))
        return valor_fp if valor_fp is not None else _num(mes.get("contratada_p"))
    return _num(mes.get(f"contratada_{posto}"))


def _vizinhos(
    serie: Sequence[Mapping[str, Any]],
    i: int,
    posto: str,
    verde: bool,
) -> tuple[float | None, float | None]:
    """Contrato real do mês anterior e do seguinte, cada um só se o mês for consecutivo."""
    atual = _ordinal(serie[i])
    ant = seg = None
    if i > 0 and _ordinal(serie[i - 1]) == atual - 1:
        ant = _contrato_real(serie[i - 1], posto, verde)
    if i < len(serie) - 1 and _ordinal(serie[i + 1]) == atual + 1:
        seg = _contrato_real(serie[i + 1], posto, verde)
    return ant, seg


def _proximo(a: float, b: float) -> bool:
    """Diferença pequena (relativa) entre a fórmula da fatura e um contrato vizinho."""
    return abs(a - b) <= TOLERANCIA_PROXIMO * max(abs(b), _EPS)


def _formula(mes: Mapping[str, Any], posto: str) -> tuple[float | None, str | None]:
    """Contrato pela fatura: ultrapassagem (ativa - ultrap) ou ativa-lim (ativa + ativa-lim)."""
    ativa = _num(mes.get(f"faturada_{posto}"))
    if ativa is None:
        return None, None
    ativa_lim = _num(mes.get(f"ativa_lim_{posto}")) or 0.0
    ultra = _num(mes.get(f"ultrapassagem_{posto}")) or 0.0
    if ultra > _EPS:
        return round(ativa - ultra, 3), "ULTRAPASSAGEM"
    if ativa_lim > _EPS:
        return round(ativa + ativa_lim, 3), "SOMA"
    return None, None


def _decidir(
    formula: float | None,
    nome_formula: str | None,
    ant: float | None,
    seg: float | None,
) -> tuple[float | None, str | None]:
    """
    Regras:
    - sem vizinhos: a fórmula da fatura sozinha basta;
    - dois vizinhos iguais: o valor deles vale (confirmado se a fórmula estiver perto);
    - só um vizinho: a fórmula precisa estar perto dele, senão nada é inferido;
    - vizinhos diferentes entre si, ou fórmula contradizendo os vizinhos: nada é inferido.
    """
    if ant is None and seg is None:
        if formula is None:
            return None, None
        return formula, nome_formula

    if ant is not None and seg is not None:
        if not _iguais(ant, seg):
            return None, None
        if formula is not None and _proximo(formula, ant):
            return ant, f"{nome_formula}+VIZINHOS"
        return ant, "VIZINHOS"

    vizinho = ant if ant is not None else seg
    if formula is not None and _proximo(formula, vizinho):
        return vizinho, f"{nome_formula}+VIZINHO"
    return None, None


def calcular_inferencias(
    meses: Sequence[Mapping[str, Any]],
) -> dict[tuple[int, int], dict[str, Any]]:
    """
    Calcula inferências para uma UC.

    Cada item de ``meses`` traz: ano, mes, modalidade, contratada_p, contratada_fp,
    faturada_p, faturada_fp, ativa_lim_p, ativa_lim_fp, ultrapassagem_p, ultrapassagem_fp
    (valores extraídos; ``ultrapassagem_*`` é a demanda kW de ultrapassagem, quando existir).
    Retorna ``{(ano, mes): {inferida_p, inferida_fp, metodo}}`` só para meses com algum valor inferido.
    """
    ordenada = sorted(meses, key=lambda m: (int(m["ano"]), int(m["mes"])))
    saida: dict[tuple[int, int], dict[str, Any]] = {}

    for i, mes in enumerate(ordenada):
        verde = modalidade_verde(mes.get("modalidade"))
        postos = ("fp",) if verde else ("p", "fp")
        resultado: dict[str, Any] = {"inferida_p": None, "inferida_fp": None, "metodo": []}

        for posto in postos:
            if _contrato_real(mes, posto, verde) is not None:
                continue
            ant, seg = _vizinhos(ordenada, i, posto, verde)
            formula, nome_formula = _formula(mes, posto)
            valor, metodo = _decidir(formula, nome_formula, ant, seg)
            if valor is not None:
                resultado[f"inferida_{posto}"] = valor
                resultado["metodo"].append(f"{posto.upper()}:{metodo}")

        if resultado["metodo"]:
            resultado["metodo"] = ";".join(resultado["metodo"])
            saida[(int(mes["ano"]), int(mes["mes"]))] = resultado

    return saida


def contrato_exibicao(
    *,
    real_p: Any,
    real_fp: Any,
    inf_p: Any,
    inf_fp: Any,
    modalidade: Any,
    metodo: str | None = None,
) -> dict[str, Any]:
    """
    Contrato para API/UI: real (PDF ou API) quando existe; senão o inferido.

    Verde: um único valor em ``fp``; ``p`` fica ``None``.
    """
    rp, rfp = _num(real_p), _num(real_fp)
    ip, ifp = _num(inf_p), _num(inf_fp)

    if modalidade_verde(modalidade):
        unico = rfp if rfp is not None else rp
        if unico is not None:
            return {"p": None, "fp": unico, "p_inferida": False, "fp_inferida": False, "metodo": None}
        if ifp is not None:
            return {"p": None, "fp": ifp, "p_inferida": False, "fp_inferida": True, "metodo": metodo}
        return {"p": None, "fp": None, "p_inferida": False, "fp_inferida": False, "metodo": None}

    p = rp if rp is not None else ip
    fp = rfp if rfp is not None else ifp
    return {
        "p": p,
        "fp": fp,
        "p_inferida": rp is None and ip is not None,
        "fp_inferida": rfp is None and ifp is not None,
        "metodo": metodo,
    }


def recalcular_inferencia_pdf(con: sqlite3.Connection) -> int:
    """Recalcula as colunas inferidas de ``consumo_pdf_mensal`` (valores reais não mudam)."""
    existe = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='consumo_pdf_mensal'"
    ).fetchone()
    if not existe:
        return 0

    # Contrato real = PDF; se faltar, contrato da API (consumo_a_mensal). Os dois contam como vizinhos.
    uc_modalidade = {
        r["codigo_uc"]: r["modalidade_uc"]
        for r in con.execute("SELECT codigo_uc, modalidade_uc FROM consumo_a_resumo")
    }
    por_uc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    meses_pdf: set[tuple[str, int, int]] = set()

    # ``demanda_ociosa`` do PDF é a linha "Demanda Ativa-Lim" (ativa-lim).
    # ``demanda_ultrapassagem`` é a linha "Demanda Ativa Ultrap" / "Demanda Ultrapas." (kW).
    for row in con.execute(
        """
        SELECT p.codigo_uc, p.ano, p.mes, p.modalidade,
               COALESCE(p.demanda_contratada_p,  a.demanda_contratada_p)  AS contratada_p,
               COALESCE(p.demanda_contratada_fp, a.demanda_contratada_fp) AS contratada_fp,
               p.demanda_faturada_p     AS faturada_p,
               p.demanda_faturada_fp    AS faturada_fp,
               p.demanda_ociosa_p       AS ativa_lim_p,
               p.demanda_ociosa_fp      AS ativa_lim_fp,
               p.demanda_ultrapassagem_p  AS ultrapassagem_p,
               p.demanda_ultrapassagem_fp AS ultrapassagem_fp
        FROM consumo_pdf_mensal p
        LEFT JOIN consumo_a_mensal a
          ON a.codigo_uc = p.codigo_uc AND a.ano = p.ano AND a.mes = p.mes
        """
    ):
        item = dict(row)
        item["modalidade"] = item["modalidade"] or uc_modalidade.get(item["codigo_uc"])
        por_uc[item["codigo_uc"]].append(item)
        meses_pdf.add((item["codigo_uc"], int(item["ano"]), int(item["mes"])))

    # Meses só da API: entram apenas como vizinhos (não recebem inferência gravada).
    for row in con.execute(
        """
        SELECT a.codigo_uc, a.ano, a.mes,
               a.demanda_contratada_p  AS contratada_p,
               a.demanda_contratada_fp AS contratada_fp
        FROM consumo_a_mensal a
        """
    ):
        chave = (row["codigo_uc"], int(row["ano"]), int(row["mes"]))
        if chave in meses_pdf:
            continue
        por_uc[row["codigo_uc"]].append(
            {
                "ano": row["ano"],
                "mes": row["mes"],
                "modalidade": uc_modalidade.get(row["codigo_uc"]),
                "contratada_p": row["contratada_p"],
                "contratada_fp": row["contratada_fp"],
                "faturada_p": None,
                "faturada_fp": None,
                "ativa_lim_p": None,
                "ativa_lim_fp": None,
                "ultrapassagem_p": None,
                "ultrapassagem_fp": None,
            }
        )

    con.execute(
        """
        UPDATE consumo_pdf_mensal
        SET demanda_contratada_inferida_p = NULL,
            demanda_contratada_inferida_fp = NULL,
            demanda_contratada_metodo = NULL
        """
    )

    atualizacoes: list[tuple[Any, ...]] = []
    for codigo, meses in por_uc.items():
        for (ano, mes), res in calcular_inferencias(meses).items():
            if (codigo, ano, mes) not in meses_pdf:
                continue
            atualizacoes.append(
                (
                    res["inferida_p"],
                    res["inferida_fp"],
                    res["metodo"],
                    codigo,
                    ano,
                    mes,
                )
            )

    if atualizacoes:
        con.executemany(
            """
            UPDATE consumo_pdf_mensal
            SET demanda_contratada_inferida_p = ?,
                demanda_contratada_inferida_fp = ?,
                demanda_contratada_metodo = ?
            WHERE codigo_uc = ? AND ano = ? AND mes = ?
            """,
            atualizacoes,
        )
    return len(atualizacoes)
