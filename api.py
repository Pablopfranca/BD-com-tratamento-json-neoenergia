"""API FastAPI sobre o SQLite do Módulo 2.

Leitura de UCs/histórico e disparo do estudo do Módulo 3 (POST).
Consumida pelo Módulo 4.

Execução (na pasta pai Modulo1_API):

    python -m uvicorn modulo2.api:app --reload --port 8000
"""

from __future__ import annotations

import csv
import io
import os
import re
import sqlite3
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Iterable, Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from . import conciliacao, db, demanda_contratada_inferencia, ingestao_servico, qualidade_demanda
from .uc_nome import (
    _digitos_uc,
    formatar_codigo_uc_fatura,
    formatar_linha_numeros,
    nome_coletiva_exibicao,
    nome_exibicao,
    numeros_exibicao,
    parece_numero_uc_aneel,
)

_MODULO2 = Path(__file__).resolve().parent
_BANCO = _MODULO2 / "data" / "neoenergia.sqlite"

# Mesma regra de ``ucConsideradaLigada`` no frontend (status vazio = ativa).
_SQL_UC_LIGADA = """
(
    TRIM(COALESCE(u.status, '')) = ''
    OR (
        LOWER(u.status) NOT LIKE '%inativ%'
        AND LOWER(u.status) NOT LIKE '%desativ%'
        AND LOWER(u.status) NOT LIKE '%desligad%'
        AND LOWER(u.status) NOT LIKE '%encerrad%'
        AND LOWER(u.status) NOT LIKE '%cancelad%'
    )
)
"""


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Garante views atualizadas (ex.: meses so-PDF em v_consumo_mensal)."""
    if _BANCO.is_file():
        con = db.conectar(_BANCO)
        try:
            db.migrar_schema(con)
            con.commit()
        finally:
            con.close()
    yield


app = FastAPI(
    title="Otimização tarifária — API",
    version="0.2.0",
    lifespan=_lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


@app.middleware("http")
async def _ingestao_somente_local(request: Request, call_next):
    """Ingestão (login no portal, upload de PDF) só na máquina que roda a API.

    Quem acessa pela rede interna usa o sistema normalmente, mas não dispara
    ingestões. Para liberar: variável de ambiente DEMANDA_INGESTAO_REMOTA=1.
    """
    if request.url.path.startswith("/api/ingestao") and not os.environ.get("DEMANDA_INGESTAO_REMOTA"):
        origem = request.client.host if request.client else ""
        if origem not in _LOOPBACK:
            return JSONResponse(
                status_code=403,
                content={"detail": "A ingestão de dados só pode ser feita no computador que hospeda o sistema."},
            )
    return await call_next(request)



def _conectar() -> sqlite3.Connection:
    if not _BANCO.is_file():
        raise HTTPException(
            status_code=503,
            detail="Banco SQLite não encontrado. Rode o tratamento (python -m modulo2.tratamento) antes.",
        )
    con = sqlite3.connect(f"file:{_BANCO.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _nome_coletiva(con: sqlite3.Connection, codigo: str | None) -> str | None:
    if not codigo:
        return None
    row = con.execute(
        "SELECT nome_apelido, nome_cliente FROM conta_coletiva WHERE codigo_uc = ?",
        (codigo,),
    ).fetchone()
    if row is None:
        return None
    exib = nome_coletiva_exibicao(row["nome_apelido"], row["nome_cliente"])
    return exib or codigo


def _coletiva_payload(row: sqlite3.Row) -> dict[str, Any]:
    exib = nome_coletiva_exibicao(row["nome_apelido"], row["nome_cliente"])
    return {
        "id": row["codigo_uc"],
        "nome": exib or row["codigo_uc"],
        "nome_apelido": row["nome_apelido"],
        "nome_titular": row["nome_cliente"],
        "numero": row["codigo_uc"],
        "n_unidades": int(row["n_unidades"]),
        "n_grupo_a": int(row["n_grupo_a"]) if "n_grupo_a" in row.keys() else 0,
        "n_unidades_ligadas": int(row["n_unidades_ligadas"])
        if "n_unidades_ligadas" in row.keys()
        else None,
        "municipio": row["end_municipio"],
        "uf": row["end_uf"],
    }


def _codigos_por_numero_uc(con: sqlite3.Connection, digitos: str) -> list[str]:
    """codigo_uc cujo número da UC (ANEEL/fatura) tem exatamente estes dígitos."""
    alvo = digitos.lstrip("0")
    if not alvo:
        return []
    fontes = ["SELECT codigo_uc, codigo_uc_aneel AS numero FROM uc WHERE codigo_uc_aneel IS NOT NULL"]
    if _tem_tabela(con, "consumo_pdf_resumo"):
        fontes.append(
            "SELECT codigo_uc, numero_uc AS numero FROM consumo_pdf_resumo WHERE numero_uc IS NOT NULL"
        )
    achados: list[str] = []
    for sql in fontes:
        for r in con.execute(sql).fetchall():
            if not parece_numero_uc_aneel(r["numero"]):
                continue
            fmt = formatar_codigo_uc_fatura(r["numero"]) or ""
            if _digitos_uc(fmt).lstrip("0") == alvo and r["codigo_uc"] not in achados:
                achados.append(r["codigo_uc"])
    return achados


def _uc_canonica(con: sqlite3.Connection, codigo: str) -> str:
    """codigo_uc canônico a partir do identificador da URL (número da UC primeiro)."""
    codigo_uc = _codigo_uc_requisicao(con, codigo)
    if codigo_uc is None:
        raise HTTPException(status_code=404, detail="Unidade consumidora não encontrada.")
    return codigo_uc


def _codigo_uc_requisicao(con: sqlite3.Connection, codigo: str) -> str | None:
    """Resolve codigo UC / instalacao informado na URL para o codigo_uc canonico."""
    bruto = codigo.strip()
    if not bruto:
        return None
    row = con.execute(
        "SELECT codigo_uc FROM uc WHERE codigo_uc = ?",
        (bruto,),
    ).fetchone()
    if row is not None:
        return row["codigo_uc"]
    digitos = "".join(ch for ch in bruto if ch.isdigit())
    # Identificador principal: número da UC (ex.: 1.604.774.032-27 ou 160477403227).
    if len(digitos) >= 9:
        por_numero = _codigos_por_numero_uc(con, digitos)
        if len(por_numero) == 1:
            return por_numero[0]
    row = con.execute(
        "SELECT codigo_uc FROM uc WHERE instalacao = ?",
        (bruto,),
    ).fetchone()
    if row is not None:
        return row["codigo_uc"]
    if len(digitos) >= 4:
        candidatos = {digitos, digitos.lstrip("0") or digitos}
        for tam in (12, 10):
            candidatos.add(digitos.zfill(tam))
        unicos: list[str] = []
        for cand in candidatos:
            row = con.execute(
                "SELECT codigo_uc FROM uc WHERE codigo_uc = ?",
                (cand,),
            ).fetchone()
            if row is not None and row["codigo_uc"] not in unicos:
                unicos.append(row["codigo_uc"])
        if len(unicos) == 1:
            return unicos[0]
    return None


def _demanda_cobrada_pdf(
    *,
    faturada_p: Any,
    faturada_fp: Any,
    medida_p: Any,
    medida_fp: Any,
    modalidade: Any,
) -> tuple[Any, Any]:
    """
    Demanda usada na cobrança (linha Demanda Ativa do PDF), não a leitura crua
    do medidor antes da correção de perdas (ex.: 2,5% em subestação aérea).
    """
    mod = (modalidade or "").upper()
    cobrada_p = faturada_p if faturada_p is not None else medida_p
    cobrada_fp = faturada_fp if faturada_fp is not None else medida_fp
    if mod == "VERDE" and faturada_p is None and faturada_fp is not None:
        cobrada_p = faturada_fp
    return cobrada_p, cobrada_fp


def _endereco(*partes: Any) -> str | None:
    texto = ", ".join(str(p).strip() for p in partes if p)
    return texto or None


def _campos_nome_numero(row: sqlite3.Row) -> dict[str, Any]:
    keys = row.keys()
    nome_fatura = row["nome_local"] if "nome_local" in keys else None
    apelido = row["nome_apelido"] if "nome_apelido" in keys else None
    numero_uc = row["numero_uc"] if "numero_uc" in keys else None
    principal, secundario = numeros_exibicao(
        row["codigo_uc"],
        numero_uc=numero_uc,
        codigo_uc_aneel=row["codigo_uc_aneel"] if "codigo_uc_aneel" in keys else None,
        instalacao=row["instalacao"] if "instalacao" in keys else None,
        codigo_cliente=row["codigo_cliente"] if "codigo_cliente" in keys else None,
    )
    return {
        "nome": nome_exibicao(apelido, nome_fatura),
        "nome_apelido": apelido,
        "nome_fatura": nome_fatura,
        "nome_titular": row["nome_cliente"] if "nome_cliente" in keys else None,
        "numero": principal,
        "numero_secundario": secundario,
        "numero_uc": numero_uc,
        "codigo_uc": row["codigo_uc"],
        "instalacao": row["instalacao"] if "instalacao" in keys else None,
        "codigo_uc_aneel": row["codigo_uc_aneel"] if "codigo_uc_aneel" in keys else None,
        "numero_linha": formatar_linha_numeros(principal, secundario),
    }


def _mapa_nomes_uc(con: sqlite3.Connection, codigos: Iterable[str]) -> dict[str, str]:
    """Nome de exibição (apelido ou fatura) para várias UCs — nunca o titular."""
    ids = [c for c in codigos if c]
    if not ids:
        return {}
    tem_resumo = _tem_tabela(con, "consumo_pdf_resumo")
    join_pr = (
        "LEFT JOIN consumo_pdf_resumo pr ON pr.codigo_uc = u.codigo_uc" if tem_resumo else ""
    )
    col_local = "pr.nome_local" if tem_resumo else "NULL AS nome_local"
    marcadores = ",".join("?" * len(ids))
    linhas = con.execute(
        f"""
        SELECT u.codigo_uc, u.nome_apelido, {col_local}
        FROM uc u
        {join_pr}
        WHERE u.codigo_uc IN ({marcadores})
        """,
        ids,
    ).fetchall()
    return {
        r["codigo_uc"]: nome_exibicao(r["nome_apelido"], r["nome_local"])
        for r in linhas
    }


def _mapa_identificacao_uc(
    con: sqlite3.Connection, codigos: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """Número da UC (principal), secundário e instalação para várias UCs.

    Mesma regra de ``numeros_exibicao`` usada nas listas e no detalhe.
    """
    ids = [c for c in codigos if c]
    if not ids:
        return {}
    tem_resumo = _tem_tabela(con, "consumo_pdf_resumo")
    join_pr = (
        "LEFT JOIN consumo_pdf_resumo pr ON pr.codigo_uc = u.codigo_uc" if tem_resumo else ""
    )
    col_numero = "pr.numero_uc" if tem_resumo else "NULL"
    col_cliente = (
        "COALESCE(pr.codigo_cliente, cad.cliente_codigo)" if tem_resumo else "cad.cliente_codigo"
    )
    marcadores = ",".join("?" * len(ids))
    linhas = con.execute(
        f"""
        SELECT u.codigo_uc, u.codigo_uc_aneel, u.instalacao,
               {col_numero} AS numero_uc, {col_cliente} AS codigo_cliente
        FROM uc u
        {join_pr}
        LEFT JOIN uc_cadastro cad ON cad.codigo_uc = u.codigo_uc
        WHERE u.codigo_uc IN ({marcadores})
        """,
        ids,
    ).fetchall()
    saida: dict[str, dict[str, Any]] = {}
    for r in linhas:
        principal, secundario = numeros_exibicao(
            r["codigo_uc"],
            numero_uc=r["numero_uc"],
            codigo_uc_aneel=r["codigo_uc_aneel"],
            instalacao=r["instalacao"],
            codigo_cliente=r["codigo_cliente"],
        )
        saida[r["codigo_uc"]] = {
            "numero": principal,
            "numero_secundario": secundario,
            "instalacao": r["instalacao"],
        }
    return saida


def _unidade_lista(row: sqlite3.Row) -> dict[str, Any]:
    keys = row.keys()
    base = _campos_nome_numero(row)
    endereco = _endereco(
        row["end_completo"] if "end_completo" in keys else None,
        row["end_logradouro"] if "end_logradouro" in keys else None,
        row["cad_bairro"] if "cad_bairro" in keys else (row["end_bairro"] if "end_bairro" in keys else None),
        row["cad_municipio"]
        if "cad_municipio" in keys
        else (row["municipio"] if "municipio" in keys else None),
        row["cad_uf"] if "cad_uf" in keys else (row["uf"] if "uf" in keys else None),
        row["end_cep"] if "end_cep" in keys else None,
    )
    return {
        "id": row["codigo_uc"],
        **base,
        "endereco": endereco,
        "status": row["status"],
        "classe_tarifaria": row["classe_tarifaria"],
        "municipio": row["municipio"] if "municipio" in row.keys() else None,
        "uf": row["uf"] if "uf" in row.keys() else None,
        "uc_coletiva": row["uc_coletiva"] if "uc_coletiva" in row.keys() else None,
        "meses_historico": int(row["meses_historico"]) if "meses_historico" in keys else 0,
        "meses_pdf": int(row["meses_pdf"]) if "meses_pdf" in keys else 0,
        "nome_local_cosern": base["nome_fatura"],
        "sem_nome": not bool(base["nome"]),
    }


def _tem_tabela(con: sqlite3.Connection, nome: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (nome,),
    ).fetchone()
    return row is not None


def _campo(row: sqlite3.Row, nome: str) -> Any:
    """Coluna opcional (bancos de estudo anteriores ao cenário atual não a têm)."""
    return row[nome] if nome in row.keys() else None


def _anualizar(valor: Any, n_meses: Any) -> float | None:
    if valor is None or not n_meses:
        return None
    return float(valor) * 12.0 / float(n_meses)


def _estudo_payload(row: sqlite3.Row) -> dict[str, Any]:
    total_v = row["custo_total_verde"]
    total_a = row["custo_total_azul"]
    recomendado = (
        None if total_v is None or total_a is None else min(float(total_v), float(total_a))
    )
    atual = _campo(row, "custo_total_atual")
    n = row["n_meses_janela"]
    return {
        "codigo_uc": row["codigo_uc"],
        "ano": row["ano"],
        "mes": row["mes"],
        "periodo": f"{row['mes']:02d}/{row['ano']}",
        "n_meses_janela": row["n_meses_janela"],
        "demanda_otima_verde": row["demanda_otima_verde"],
        "custo_demanda_verde": row["custo_demanda_verde"],
        "custo_energia_verde": row["custo_energia_verde"],
        "custo_total_verde": row["custo_total_verde"],
        "demanda_otima_azul_p": row["demanda_otima_azul_p"],
        "demanda_otima_azul_fp": row["demanda_otima_azul_fp"],
        "custo_demanda_azul_p": row["custo_demanda_azul_p"],
        "custo_demanda_azul_fp": row["custo_demanda_azul_fp"],
        "custo_energia_azul": row["custo_energia_azul"],
        "custo_total_azul": row["custo_total_azul"],
        "modalidade_recomendada": row["modalidade_recomendada"],
        "tarifa_ref": _campo(row, "tarifa_ref"),
        "modalidade_atual": _campo(row, "modalidade_atual"),
        "custo_total_atual": atual,
        "custo_total_recomendado": recomendado,
        "economia_janela": _campo(row, "economia_janela"),
        "economia_anual_estimada": _campo(row, "economia_anual_estimada"),
        "custo_atual_anual_estimado": _anualizar(atual, n),
        "custo_recomendado_anual_estimado": _anualizar(recomendado, n),
    }


def _classe_uc(con: sqlite3.Connection, codigo: str) -> str | None:
    row = con.execute(
        "SELECT classe_tarifaria FROM uc WHERE codigo_uc = ?",
        (codigo,),
    ).fetchone()
    return None if row is None else row["classe_tarifaria"]


def _importar_modulo3():
    try:
        from modulo3 import engine, tarifas_db
    except ImportError as exc:
        raise HTTPException(
            status_code=501,
            detail="Módulo 3 não disponível neste ambiente. Instale pandas e rode a API na pasta pai.",
        ) from exc
    return engine, tarifas_db


def _rodar_estudo(codigo_uc: str) -> None:
    engine, _ = _importar_modulo3()
    engine.processar(_BANCO, codigo_uc=codigo_uc)


def _rodar_estudo_lote(codigos: list[str]) -> None:
    """Uma única passada do motor para várias UCs (uma transação de gravação)."""
    engine, _ = _importar_modulo3()
    engine.processar(_BANCO, codigos_uc=codigos)


def _conectar_escrita() -> sqlite3.Connection:
    if not _BANCO.is_file():
        raise HTTPException(
            status_code=503,
            detail="Banco SQLite não encontrado. Rode o tratamento (python -m modulo2.tratamento) antes.",
        )
    con = sqlite3.connect(str(_BANCO), timeout=10)
    con.row_factory = sqlite3.Row
    return con


@app.get("/api/health")
def health() -> dict[str, Any]:
    estudo = False
    if _BANCO.is_file():
        con = sqlite3.connect(f"file:{_BANCO.as_posix()}?mode=ro", uri=True)
        try:
            estudo = _tem_tabela(con, "estudo_demanda_otima")
        finally:
            con.close()
    return {"status": "ok", "banco": str(_BANCO), "estudo_demanda_otima": estudo}


@app.get("/api/unidades")
def listar_unidades() -> list[dict[str, Any]]:
    con = _conectar()
    try:
        tem_pdf = _tem_tabela(con, "consumo_pdf_mensal")
        sql_pdf = (
            """
            LEFT JOIN (
                SELECT codigo_uc, COUNT(*) AS meses_pdf
                FROM consumo_pdf_mensal
                GROUP BY codigo_uc
            ) pdf ON pdf.codigo_uc = v.codigo_uc
            """
            if tem_pdf
            else ""
        )
        col_pdf = "COALESCE(pdf.meses_pdf, 0) AS meses_pdf" if tem_pdf else "0 AS meses_pdf"
        tem_resumo_pdf = _tem_tabela(con, "consumo_pdf_resumo")
        join_pdf = (
            "LEFT JOIN consumo_pdf_resumo pr ON pr.codigo_uc = v.codigo_uc"
            if tem_resumo_pdf
            else ""
        )
        col_local = "pr.nome_local" if tem_resumo_pdf else "NULL AS nome_local"
        col_numero_uc = "pr.numero_uc" if tem_resumo_pdf else "NULL AS numero_uc"
        col_cliente_lista = (
            "COALESCE(pr.codigo_cliente, cad.cliente_codigo) AS codigo_cliente"
            if tem_resumo_pdf
            else "cad.cliente_codigo AS codigo_cliente"
        )
        ordem_nome = (
            "COALESCE(NULLIF(TRIM(u.nome_apelido), ''), NULLIF(TRIM(pr.nome_local), ''), v.codigo_uc)"
            if tem_resumo_pdf
            else "COALESCE(NULLIF(TRIM(u.nome_apelido), ''), v.codigo_uc)"
        )
        sem_nome_ordem = (
            "CASE WHEN TRIM(COALESCE(u.nome_apelido, '')) = '' "
            "AND TRIM(COALESCE(pr.nome_local, '')) = '' THEN 1 ELSE 0 END"
            if tem_resumo_pdf
            else "CASE WHEN TRIM(COALESCE(u.nome_apelido, '')) = '' THEN 1 ELSE 0 END"
        )
        linhas = con.execute(
            f"""
            SELECT
                v.codigo_uc,
                v.nome_cliente,
                u.nome_apelido,
                {col_local},
                {col_numero_uc},
                {col_cliente_lista},
                v.status,
                v.classe_tarifaria,
                v.municipio,
                v.uf,
                v.uc_coletiva,
                v.instalacao,
                v.codigo_uc_aneel,
                u.end_logradouro,
                u.end_bairro,
                u.end_cep,
                u.end_uf,
                cad.end_completo,
                cad.end_bairro AS cad_bairro,
                cad.end_municipio AS cad_municipio,
                cad.end_uf AS cad_uf,
                COALESCE(hist.meses_historico, 0) AS meses_historico,
                {col_pdf}
            FROM v_uc v
            JOIN uc u ON u.codigo_uc = v.codigo_uc
            LEFT JOIN uc_cadastro cad ON cad.codigo_uc = v.codigo_uc
            LEFT JOIN (
                SELECT codigo_uc, COUNT(*) AS meses_historico
                FROM v_consumo_mensal
                GROUP BY codigo_uc
            ) hist ON hist.codigo_uc = v.codigo_uc
            {sql_pdf}
            {join_pdf}
            ORDER BY {sem_nome_ordem}, {ordem_nome} COLLATE NOCASE, v.codigo_uc
            """
        ).fetchall()
        return [_unidade_lista(r) for r in linhas]
    finally:
        con.close()


@app.get("/api/unidades/{codigo}")
def obter_unidade(codigo: str) -> dict[str, Any]:
    con = _conectar()
    try:
        codigo_uc = _codigo_uc_requisicao(con, codigo)
        if codigo_uc is None:
            raise HTTPException(status_code=404, detail="Unidade consumidora não encontrada.")
        tem_resumo_pdf = _tem_tabela(con, "consumo_pdf_resumo")
        join_pr = (
            "LEFT JOIN consumo_pdf_resumo pr ON pr.codigo_uc = v.codigo_uc"
            if tem_resumo_pdf
            else ""
        )
        col_pr = "pr.nome_local" if tem_resumo_pdf else "NULL AS nome_local"
        col_nuc = "pr.numero_uc" if tem_resumo_pdf else "NULL AS numero_uc"
        col_cliente_det = (
            "COALESCE(pr.codigo_cliente, c.cliente_codigo) AS codigo_cliente"
            if tem_resumo_pdf
            else "c.cliente_codigo AS codigo_cliente"
        )
        row = con.execute(
            f"""
            SELECT
                v.*,
                u.nome_apelido,
                {col_pr},
                {col_nuc},
                {col_cliente_det},
                u.end_logradouro, u.end_bairro, u.end_municipio, u.end_cep, u.end_uf,
                c.end_completo, c.end_bairro AS cad_bairro, c.end_municipio AS cad_municipio,
                c.end_uf AS cad_uf
            FROM v_uc v
            JOIN uc u ON u.codigo_uc = v.codigo_uc
            LEFT JOIN uc_cadastro c ON c.codigo_uc = v.codigo_uc
            {join_pr}
            WHERE v.codigo_uc = ?
            """,
            (codigo_uc,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Unidade consumidora não encontrada.")

        cons = con.execute(
            """
            SELECT AVG(energia_kwh) AS media, COUNT(*) AS n
            FROM v_consumo_mensal
            WHERE codigo_uc = ?
            """,
            (codigo_uc,),
        ).fetchone()
        fat = con.execute(
            """
            SELECT COUNT(*) AS n, AVG(valor_emissao) AS media
            FROM fatura
            WHERE codigo_uc = ?
            """,
            (codigo_uc,),
        ).fetchone()
        dem = con.execute(
            """
            SELECT demanda_contratada_p, demanda_contratada_fp,
                   NULL AS demanda_contratada_inferida_p,
                   NULL AS demanda_contratada_inferida_fp,
                   NULL AS demanda_contratada_metodo,
                   NULL AS modalidade
            FROM consumo_a_mensal
            WHERE codigo_uc = ?
            ORDER BY ano DESC, mes DESC
            LIMIT 1
            """,
            (codigo_uc,),
        ).fetchone()
        if dem is None or (
            dem["demanda_contratada_p"] is None and dem["demanda_contratada_fp"] is None
        ):
            dem = con.execute(
                """
                SELECT demanda_contratada_p, demanda_contratada_fp,
                       demanda_contratada_inferida_p,
                       demanda_contratada_inferida_fp,
                       demanda_contratada_metodo,
                       modalidade
                FROM consumo_pdf_mensal
                WHERE codigo_uc = ?
                ORDER BY ano DESC, mes DESC
                LIMIT 1
                """,
                (codigo_uc,),
            ).fetchone()

        endereco = _endereco(
            row["end_completo"] or row["end_logradouro"],
            row["cad_bairro"] or row["end_bairro"],
            row["cad_municipio"] or row["end_municipio"] or row["municipio"],
            row["cad_uf"] or row["end_uf"] or row["uf"],
            row["end_cep"],
        )

        contr = demanda_contratada_inferencia.contrato_exibicao(
            real_p=dem["demanda_contratada_p"] if dem else None,
            real_fp=dem["demanda_contratada_fp"] if dem else None,
            inf_p=dem["demanda_contratada_inferida_p"] if dem else None,
            inf_fp=dem["demanda_contratada_inferida_fp"] if dem else None,
            modalidade=row["modalidade_uc"] or (dem["modalidade"] if dem else None),
            metodo=dem["demanda_contratada_metodo"] if dem else None,
        )
        p, fp = contr["p"], contr["fp"]
        demanda = None
        if p is not None and fp is not None:
            demanda = max(p, fp)
        elif fp is not None:
            demanda = fp
        elif p is not None:
            demanda = p

        suspeita = qualidade_demanda.resumo_uc_suspeita(con, codigo_uc)
        pdf = (
            conciliacao.resumo_uc(con, codigo_uc)
            if _tem_tabela(con, "divergencia_pdf_api")
            else {}
        )

        campos = _campos_nome_numero(row)
        return {
            "id": row["codigo_uc"],
            **campos,
            "nome_local_cosern": campos["nome_fatura"],
            "status": row["status"],
            "endereco": endereco,
            "classe_tarifaria": row["classe_tarifaria"],
            "familia_tarifaria": row["familia_tarifaria"],
            "grupo_tensao": row["grupo_tensao"],
            "sub_grupo": row["sub_grupo"],
            "modalidade_uc": row["modalidade_uc"],
            "fase": row["fase"],
            "demanda_contratada_kw": demanda,
            "demanda_contratada_ponta_kw": p,
            "demanda_contratada_fp_kw": fp,
            "consumo_medio_kwh": cons["media"] if cons else None,
            "meses_historico": cons["n"] if cons else 0,
            "n_faturas": fat["n"] if fat else 0,
            "valor_medio_fatura": fat["media"] if fat else None,
            "uc_coletiva": row["uc_coletiva"],
            "uc_coletiva_nome": _nome_coletiva(con, row["uc_coletiva"]),
            "demanda_medida_suspeita": suspeita["demanda_medida_suspeita"],
            "meses_demanda_suspeita": suspeita["meses_demanda_suspeita"],
            "meses_com_demanda": suspeita["meses_com_demanda"],
            "tem_pdf": pdf.get("tem_pdf", False),
            "meses_pdf": pdf.get("meses_pdf", 0),
            "divergencias_criticas": pdf.get("divergencias_criticas", 0),
            "divergencias_alerta": pdf.get("divergencias_alerta", 0),
            "api_usou_contratada": pdf.get("api_usou_contratada", 0),
        }
    finally:
        con.close()


class NomeApelidoCorpo(BaseModel):
    nome_apelido: str | None = Field(
        None,
        max_length=200,
        description="Apelido na tela; vazio remove (volta a usar só o nome extraído da fatura).",
    )


@app.patch("/api/unidades/{codigo}/nome")
def atualizar_nome_apelido(codigo: str, corpo: NomeApelidoCorpo) -> dict[str, Any]:
    """Grava o apelido do usuário em uc.nome_apelido (não altera nome_fatura/PDF nem titular da API)."""
    con = _conectar_escrita()
    try:
        codigo_uc = _codigo_uc_requisicao(con, codigo)
        if codigo_uc is None:
            raise HTTPException(status_code=404, detail="Unidade consumidora não encontrada.")
        nome = (corpo.nome_apelido or "").strip()
        with con:
            con.execute(
                "UPDATE uc SET nome_apelido = ? WHERE codigo_uc = ?",
                (nome or None, codigo_uc),
            )
    finally:
        con.close()
    return obter_unidade(codigo_uc)


@app.get("/api/unidades/{codigo}/historico")
def historico_unidade(codigo: str) -> list[dict[str, Any]]:
    con = _conectar()
    try:
        codigo_uc = _codigo_uc_requisicao(con, codigo)
        if codigo_uc is None:
            raise HTTPException(status_code=404, detail="Unidade consumidora não encontrada.")

        linhas = con.execute(
            """
            SELECT
                v.origem,
                v.ano,
                v.mes,
                v.energia_kwh,
                v.energia_ponta_kwh,
                v.energia_fp_kwh,
                v.demanda_medida_p,
                v.demanda_medida_fp,
                v.valor,
                COALESCE(p.demanda_contratada_p, a.demanda_contratada_p)   AS demanda_contratada_p,
                COALESCE(p.demanda_contratada_fp, a.demanda_contratada_fp) AS demanda_contratada_fp,
                COALESCE(a.demanda_medida_suspeita, 0) AS demanda_medida_suspeita,
                p.demanda_medida_p  AS pdf_demanda_medida_p,
                p.demanda_medida_fp AS pdf_demanda_medida_fp,
                p.demanda_faturada_p  AS pdf_demanda_faturada_p,
                p.demanda_faturada_fp AS pdf_demanda_faturada_fp,
                p.demanda_ociosa_p    AS pdf_ativa_lim_p,
                p.demanda_ociosa_fp   AS pdf_ativa_lim_fp,
                p.demanda_ultrapassagem_p  AS pdf_ultrapassagem_p,
                p.demanda_ultrapassagem_fp AS pdf_ultrapassagem_fp,
                p.demanda_contratada_inferida_p  AS pdf_inferida_p,
                p.demanda_contratada_inferida_fp AS pdf_inferida_fp,
                p.demanda_contratada_metodo      AS pdf_contratada_metodo,
                p.modalidade AS pdf_modalidade,
                p.consumo_ativa_p   AS pdf_consumo_ativa_p,
                p.consumo_ativa_fp  AS pdf_consumo_ativa_fp,
                vu.modalidade_uc,
                b.media_diaria_kwh,
                b.dias_periodo
            FROM v_consumo_mensal v
            JOIN v_uc vu ON vu.codigo_uc = v.codigo_uc
            LEFT JOIN consumo_a_mensal a
                ON a.codigo_uc = v.codigo_uc
               AND a.ano = v.ano
               AND a.mes = v.mes
               AND v.origem IN ('A', 'B_OPTANTE')
            LEFT JOIN consumo_pdf_mensal p
                ON p.codigo_uc = v.codigo_uc
               AND p.ano = v.ano
               AND p.mes = v.mes
            LEFT JOIN (
                SELECT
                    codigo_uc,
                    ano,
                    mes,
                    AVG(media_diaria_kwh) AS media_diaria_kwh,
                    MAX(dias_periodo) AS dias_periodo
                FROM consumo_b
                GROUP BY codigo_uc, ano, mes
            ) b
                ON b.codigo_uc = v.codigo_uc
               AND b.ano = v.ano
               AND b.mes = v.mes
               AND v.origem = 'B'
            WHERE v.codigo_uc = ?
            ORDER BY v.ano DESC, v.mes DESC
            """,
            (codigo_uc,),
        ).fetchall()

        saida: list[dict[str, Any]] = []
        for r in linhas:
            tem_pdf_consumo_p = r["pdf_consumo_ativa_p"] is not None
            tem_pdf_consumo_fp = r["pdf_consumo_ativa_fp"] is not None
            pdf_dem_p, pdf_dem_fp = _demanda_cobrada_pdf(
                faturada_p=r["pdf_demanda_faturada_p"],
                faturada_fp=r["pdf_demanda_faturada_fp"],
                medida_p=r["pdf_demanda_medida_p"],
                medida_fp=r["pdf_demanda_medida_fp"],
                modalidade=r["pdf_modalidade"],
            )
            tem_pdf_demanda = pdf_dem_p is not None or pdf_dem_fp is not None
            tem_pdf = tem_pdf_demanda or tem_pdf_consumo_p or tem_pdf_consumo_fp
            demanda_p = pdf_dem_p if pdf_dem_p is not None else r["demanda_medida_p"]
            demanda_fp = pdf_dem_fp if pdf_dem_fp is not None else r["demanda_medida_fp"]
            fonte_demanda_p = "PDF" if pdf_dem_p is not None else "API"
            fonte_demanda_fp = "PDF" if pdf_dem_fp is not None else "API"

            contr = demanda_contratada_inferencia.contrato_exibicao(
                real_p=r["demanda_contratada_p"],
                real_fp=r["demanda_contratada_fp"],
                inf_p=r["pdf_inferida_p"],
                inf_fp=r["pdf_inferida_fp"],
                modalidade=r["pdf_modalidade"] or r["modalidade_uc"],
                metodo=r["pdf_contratada_metodo"],
            )

            saida.append(
                {
                    "origem": r["origem"],
                    "ano": r["ano"],
                    "mes": r["mes"],
                    "periodo": f"{r['mes']:02d}/{r['ano']}",
                    "energia_kwh": r["energia_kwh"],
                    "energia_ponta_kwh": r["energia_ponta_kwh"],
                    "energia_fp_kwh": r["energia_fp_kwh"],
                    "demanda_medida_p_kw": demanda_p,
                    "demanda_medida_fp_kw": demanda_fp,
                    "demanda_contratada_p_kw": contr["p"],
                    "demanda_contratada_fp_kw": contr["fp"],
                    "demanda_contratada_p_inferida": contr["p_inferida"],
                    "demanda_contratada_fp_inferida": contr["fp_inferida"],
                    "demanda_contratada_metodo": contr["metodo"],
                    "demanda_faturada_p_kw": r["pdf_demanda_faturada_p"],
                    "demanda_faturada_fp_kw": r["pdf_demanda_faturada_fp"],
                    "demanda_medida_suspeita": bool(r["demanda_medida_suspeita"]),
                    "fonte": "PDF" if tem_pdf else "API",
                    "fonte_demanda": fonte_demanda_p,
                    "fonte_demanda_fp": fonte_demanda_fp,
                    "fonte_energia": (
                        "PDF" if (tem_pdf_consumo_p or tem_pdf_consumo_fp) else "API"
                    ),
                    "fonte_energia_ponta": "PDF" if tem_pdf_consumo_p else "API",
                    "fonte_energia_fp": "PDF" if tem_pdf_consumo_fp else "API",
                    "fonte_valor": "PDF" if tem_pdf else "API",
                    "valor": r["valor"],
                    "media_diaria_kwh": r["media_diaria_kwh"],
                    "dias_periodo": r["dias_periodo"],
                }
            )
        return saida
    finally:
        con.close()


@app.get("/api/unidades/{codigo}/divergencias")
def divergencias_unidade(codigo: str) -> dict[str, Any]:
    """Conciliacao PDF (Modulo 1B) x API Cosern. O PDF e a fonte de verdade."""
    con = _conectar()
    try:
        codigo = _uc_canonica(con, codigo)

        if not _tem_tabela(con, "divergencia_pdf_api"):
            return {
                "tem_pdf": False,
                "meses_pdf": 0,
                "comparacoes": 0,
                "divergencias_criticas": 0,
                "divergencias_alerta": 0,
                "api_usou_contratada": 0,
                "divergencias": [],
            }

        return conciliacao.resumo_uc(con, codigo)
    finally:
        con.close()


@app.patch("/api/contas-coletivas/{codigo}/nome")
def atualizar_nome_apelido_coletiva(codigo: str, corpo: NomeApelidoCorpo) -> dict[str, Any]:
    """Apelido da conta coletiva (não altera o nome do titular no cadastro)."""
    con = _conectar_escrita()
    try:
        existe = con.execute(
            "SELECT 1 FROM conta_coletiva WHERE codigo_uc = ?",
            (codigo.strip(),),
        ).fetchone()
        if existe is None:
            raise HTTPException(status_code=404, detail="Conta coletiva não encontrada.")
        nome = (corpo.nome_apelido or "").strip()
        with con:
            con.execute(
                "UPDATE conta_coletiva SET nome_apelido = ? WHERE codigo_uc = ?",
                (nome or None, codigo.strip()),
            )
    finally:
        con.close()
    return obter_coletiva(codigo)


@app.get("/api/contas-coletivas")
def listar_coletivas() -> list[dict[str, Any]]:
    con = _conectar()
    try:
        ligada = _SQL_UC_LIGADA.strip()
        linhas = con.execute(
            f"""
            SELECT
                c.codigo_uc,
                c.nome_cliente,
                c.nome_apelido,
                c.end_municipio,
                c.end_uf,
                (
                    SELECT COUNT(*) FROM uc u WHERE u.uc_coletiva = c.codigo_uc
                ) AS n_unidades,
                (
                    SELECT COUNT(*) FROM uc u
                    WHERE u.uc_coletiva = c.codigo_uc AND u.classe_tarifaria = 'A'
                ) AS n_grupo_a,
                (
                    SELECT COUNT(*) FROM uc u
                    WHERE u.uc_coletiva = c.codigo_uc AND {ligada}
                ) AS n_unidades_ligadas
            FROM conta_coletiva c
            ORDER BY
                COALESCE(NULLIF(TRIM(c.nome_apelido), ''), NULLIF(TRIM(c.nome_cliente), ''), c.codigo_uc)
                COLLATE NOCASE,
                c.codigo_uc
            """
        ).fetchall()
        return [_coletiva_payload(r) for r in linhas]
    finally:
        con.close()


def _resumo_coletiva(
    con: sqlite3.Connection,
    codigo: str,
    unidades: list[sqlite3.Row],
) -> dict[str, Any]:
    """Quantidades e custo médio das UCs da conta (últimos 12 meses de cada UC)."""
    por_classe: dict[str, int] = {"A": 0, "B": 0, "B_OPTANTE": 0}
    for u in unidades:
        classe = u["classe_tarifaria"] or ""
        por_classe[classe] = por_classe.get(classe, 0) + 1

    # Série mensal de cada UC; a janela de 12 meses é aplicada por UC em Python
    # (a view v_consumo_mensal é uma UNION e ficaria cara numa subconsulta correlata).
    linhas = con.execute(
        """
        SELECT m.codigo_uc, m.ano, m.mes, m.energia_kwh, m.valor
        FROM v_consumo_mensal m
        JOIN uc u ON u.codigo_uc = m.codigo_uc
        WHERE u.uc_coletiva = ?
        """,
        (codigo,),
    ).fetchall()
    series: dict[str, list[tuple[int, Any, Any]]] = {}
    for r in linhas:
        series.setdefault(r["codigo_uc"], []).append(
            (int(r["ano"]) * 12 + int(r["mes"]), r["energia_kwh"], r["valor"])
        )

    consumo_mensal = 0.0
    valor_mensal = 0.0
    n_historico = 0
    n_valor = 0
    for pontos in series.values():
        ultimo = max(p[0] for p in pontos)
        janela = [p for p in pontos if p[0] > ultimo - 12]
        kwh = [float(p[1]) for p in janela if p[1] is not None]
        rs = [float(p[2]) for p in janela if p[2] is not None]
        if kwh:
            n_historico += 1
            consumo_mensal += sum(kwh) / len(kwh)
        if rs:
            n_valor += 1
            valor_mensal += sum(rs) / len(rs)

    return {
        "n_unidades": len(unidades),
        "n_grupo_a": por_classe.get("A", 0),
        "n_grupo_b": por_classe.get("B", 0),
        "n_b_optante": por_classe.get("B_OPTANTE", 0),
        "n_com_historico": n_historico,
        "consumo_mensal_total_kwh": consumo_mensal if n_historico else None,
        "n_com_valor": n_valor,
        "valor_mensal_total": valor_mensal if n_valor else None,
        "valor_anual_estimado": valor_mensal * 12.0 if n_valor else None,
    }


@app.get("/api/contas-coletivas/{codigo}")
def obter_coletiva(codigo: str) -> dict[str, Any]:
    con = _conectar()
    try:
        row = con.execute(
            "SELECT * FROM conta_coletiva WHERE codigo_uc = ?",
            (codigo,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Conta coletiva não encontrada.")

        tem_pdf = _tem_tabela(con, "consumo_pdf_mensal")
        sql_pdf = (
            """
            LEFT JOIN (
                SELECT codigo_uc, COUNT(*) AS meses_pdf
                FROM consumo_pdf_mensal
                GROUP BY codigo_uc
            ) pdf ON pdf.codigo_uc = v.codigo_uc
            """
            if tem_pdf
            else ""
        )
        col_pdf = "COALESCE(pdf.meses_pdf, 0) AS meses_pdf" if tem_pdf else "0 AS meses_pdf"
        tem_resumo_pdf = _tem_tabela(con, "consumo_pdf_resumo")
        join_pdf = (
            "LEFT JOIN consumo_pdf_resumo pr ON pr.codigo_uc = v.codigo_uc"
            if tem_resumo_pdf
            else ""
        )
        col_local = "pr.nome_local" if tem_resumo_pdf else "NULL AS nome_local"
        col_numero_uc = "pr.numero_uc" if tem_resumo_pdf else "NULL AS numero_uc"
        col_cliente_lista = (
            "COALESCE(pr.codigo_cliente, cad.cliente_codigo) AS codigo_cliente"
            if tem_resumo_pdf
            else "cad.cliente_codigo AS codigo_cliente"
        )
        ordem_nome = (
            "COALESCE(NULLIF(TRIM(u.nome_apelido), ''), NULLIF(TRIM(pr.nome_local), ''), v.codigo_uc)"
            if tem_resumo_pdf
            else "COALESCE(NULLIF(TRIM(u.nome_apelido), ''), v.codigo_uc)"
        )
        sem_nome_ordem = (
            "CASE WHEN TRIM(COALESCE(u.nome_apelido, '')) = '' "
            "AND TRIM(COALESCE(pr.nome_local, '')) = '' THEN 1 ELSE 0 END"
            if tem_resumo_pdf
            else "CASE WHEN TRIM(COALESCE(u.nome_apelido, '')) = '' THEN 1 ELSE 0 END"
        )
        ligada_ordem = f"CASE WHEN {_SQL_UC_LIGADA.strip()} THEN 0 ELSE 1 END"
        unidades = con.execute(
            f"""
            SELECT
                v.codigo_uc,
                v.nome_cliente,
                u.nome_apelido,
                {col_local},
                {col_numero_uc},
                {col_cliente_lista},
                v.status,
                v.classe_tarifaria,
                v.municipio,
                v.uf,
                v.uc_coletiva,
                v.instalacao,
                v.codigo_uc_aneel,
                u.end_logradouro,
                u.end_bairro,
                u.end_cep,
                u.end_uf,
                cad.end_completo,
                cad.end_bairro AS cad_bairro,
                cad.end_municipio AS cad_municipio,
                cad.end_uf AS cad_uf,
                COALESCE(hist.meses_historico, 0) AS meses_historico,
                {col_pdf}
            FROM v_uc v
            JOIN uc u ON u.codigo_uc = v.codigo_uc
            LEFT JOIN uc_cadastro cad ON cad.codigo_uc = v.codigo_uc
            LEFT JOIN (
                SELECT codigo_uc, COUNT(*) AS meses_historico
                FROM v_consumo_mensal
                GROUP BY codigo_uc
            ) hist ON hist.codigo_uc = v.codigo_uc
            {sql_pdf}
            {join_pdf}
            WHERE v.uc_coletiva = ?
            ORDER BY {ligada_ordem}, {sem_nome_ordem}, {ordem_nome} COLLATE NOCASE, v.codigo_uc
            """,
            (codigo,),
        ).fetchall()

        medias = con.execute(
            """
            SELECT AVG(m.energia_kwh) AS media
            FROM v_consumo_mensal m
            JOIN uc u ON u.codigo_uc = m.codigo_uc
            WHERE u.uc_coletiva = ?
            """,
            (codigo,),
        ).fetchone()
        demandas = con.execute(
            """
            SELECT a.codigo_uc,
                   MAX(COALESCE(a.demanda_contratada_p, 0)) AS p,
                   MAX(COALESCE(a.demanda_contratada_fp, 0)) AS fp
            FROM consumo_a_mensal a
            JOIN uc u ON u.codigo_uc = a.codigo_uc
            WHERE u.uc_coletiva = ?
            GROUP BY a.codigo_uc
            """,
            (codigo,),
        ).fetchall()
        demanda_total = sum(max(d["p"] or 0, d["fp"] or 0) for d in demandas) or None

        titulo = nome_coletiva_exibicao(row["nome_apelido"], row["nome_cliente"])
        return {
            "resumo": _resumo_coletiva(con, codigo, unidades),
            "id": row["codigo_uc"],
            "nome": titulo or row["codigo_uc"],
            "nome_apelido": row["nome_apelido"],
            "nome_titular": row["nome_cliente"],
            "numero": row["codigo_uc"],
            "endereco": _endereco(
                row["end_logradouro"],
                row["end_bairro"],
                row["end_municipio"],
                row["end_uf"],
                row["end_cep"],
            ),
            "n_unidades": len(unidades),
            "consumo_medio_kwh": medias["media"] if medias else None,
            "demanda_contratada_kw": demanda_total,
            "unidades": [_unidade_lista(u) for u in unidades],
        }
    finally:
        con.close()


@app.get("/api/unidades/{codigo}/estudo")
def obter_estudo_unidade(codigo: str) -> dict[str, Any]:
    con = _conectar()
    try:
        codigo = _uc_canonica(con, codigo)
        if _classe_uc(con, codigo) is None:
            raise HTTPException(status_code=404, detail="Unidade consumidora não encontrada.")
        if not _tem_tabela(con, "estudo_demanda_otima"):
            raise HTTPException(status_code=404, detail="Estudo ainda não calculado.")
        row = con.execute(
            """
            SELECT * FROM estudo_demanda_otima
            WHERE codigo_uc = ?
            ORDER BY ano DESC, mes DESC
            LIMIT 1
            """,
            (codigo,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Estudo ainda não calculado.")
        return _estudo_payload(row)
    finally:
        con.close()


@app.get("/api/unidades/{codigo}/estudo/historico")
def historico_estudo_unidade(codigo: str) -> list[dict[str, Any]]:
    con = _conectar()
    try:
        codigo = _uc_canonica(con, codigo)
        if _classe_uc(con, codigo) is None:
            raise HTTPException(status_code=404, detail="Unidade consumidora não encontrada.")
        if not _tem_tabela(con, "estudo_demanda_otima"):
            return []
        linhas = con.execute(
            """
            SELECT * FROM estudo_demanda_otima
            WHERE codigo_uc = ?
            ORDER BY ano DESC, mes DESC
            """,
            (codigo,),
        ).fetchall()
        return [_estudo_payload(r) for r in linhas]
    finally:
        con.close()


@app.post("/api/unidades/{codigo}/estudo")
def calcular_estudo_unidade(codigo: str) -> dict[str, Any]:
    con = _conectar()
    try:
        codigo = _uc_canonica(con, codigo)
        classe = _classe_uc(con, codigo)
        if classe is None:
            raise HTTPException(status_code=404, detail="Unidade consumidora não encontrada.")
        if classe != "A":
            raise HTTPException(
                status_code=422,
                detail="Demanda ótima aplica-se apenas a unidades do Grupo A.",
            )
    finally:
        con.close()
    _rodar_estudo(codigo)
    try:
        return obter_estudo_unidade(codigo)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(
                status_code=422,
                detail="Não há histórico de demanda medida para calcular o estudo.",
            ) from exc
        raise


@app.get("/api/unidades/{codigo}/estudo.csv")
def exportar_estudo_csv(codigo: str) -> Response:
    linhas = historico_estudo_unidade(codigo)
    if not linhas:
        raise HTTPException(status_code=404, detail="Estudo ainda não calculado.")
    buf = io.StringIO()
    campos = list(linhas[0].keys())
    writer = csv.DictWriter(buf, fieldnames=campos, delimiter=";", lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(linhas)
    nome = f"estudo_demanda_{codigo}.csv"
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{nome}"'},
    )


def _economia_coletiva(estudos: list[dict[str, Any]]) -> dict[str, Any]:
    """Oportunidade de economia da conta: soma dos cenários anualizados por UC.

    Só entram UCs com cenário atual conhecido (modalidade e contrato do PDF). Janelas
    com menos de 12 meses são anualizadas (×12/n) e contadas como estimativa parcial.
    """
    com_base = [e for e in estudos if e.get("economia_anual_estimada") is not None]
    atual = sum(e["custo_atual_anual_estimado"] or 0.0 for e in com_base)
    recomendado = sum(e["custo_recomendado_anual_estimado"] or 0.0 for e in com_base)
    economia = sum(e["economia_anual_estimada"] or 0.0 for e in com_base)
    return {
        "n_com_cenario_atual": len(com_base),
        "n_sem_cenario_atual": len(estudos) - len(com_base),
        "n_estimativa_parcial": sum(1 for e in com_base if (e["n_meses_janela"] or 0) < 12),
        "n_trocar_modalidade": sum(
            1 for e in com_base if e["modalidade_atual"] != e["modalidade_recomendada"]
        ),
        "custo_atual_anual": atual if com_base else None,
        "custo_recomendado_anual": recomendado if com_base else None,
        "economia_anual": economia if com_base else None,
        "economia_pct": (economia / atual * 100.0) if com_base and atual else None,
    }


@app.get("/api/contas-coletivas/{codigo}/estudo")
def obter_estudo_coletiva(codigo: str) -> dict[str, Any]:
    con = _conectar()
    try:
        existe = con.execute(
            "SELECT 1 FROM conta_coletiva WHERE codigo_uc = ?",
            (codigo,),
        ).fetchone()
        if existe is None:
            raise HTTPException(status_code=404, detail="Conta coletiva não encontrada.")
        unidades_a = con.execute(
            """
            SELECT codigo_uc, classe_tarifaria
            FROM v_uc
            WHERE uc_coletiva = ? AND classe_tarifaria = 'A'
            ORDER BY codigo_uc
            """,
            (codigo,),
        ).fetchall()
        nomes = _mapa_nomes_uc(con, [u["codigo_uc"] for u in unidades_a])
        ident = _mapa_identificacao_uc(con, [u["codigo_uc"] for u in unidades_a])
        estudos: list[dict[str, Any]] = []
        if _tem_tabela(con, "estudo_demanda_otima"):
            for u in unidades_a:
                row = con.execute(
                    """
                    SELECT * FROM estudo_demanda_otima
                    WHERE codigo_uc = ?
                    ORDER BY ano DESC, mes DESC
                    LIMIT 1
                    """,
                    (u["codigo_uc"],),
                ).fetchone()
                if row is not None:
                    payload = _estudo_payload(row)
                    payload["nome"] = nomes.get(u["codigo_uc"]) or u["codigo_uc"]
                    payload["numero"] = ident.get(u["codigo_uc"], {}).get("numero")
                    payload["numero_secundario"] = ident.get(u["codigo_uc"], {}).get(
                        "numero_secundario"
                    )
                    payload["instalacao"] = ident.get(u["codigo_uc"], {}).get("instalacao")
                    estudos.append(payload)
        n_verde = sum(1 for e in estudos if e["modalidade_recomendada"] == "VERDE")
        n_azul = sum(1 for e in estudos if e["modalidade_recomendada"] == "AZUL")
        com_estudo = {e["codigo_uc"] for e in estudos}
        return {
            "id": codigo,
            "n_grupo_a": len(unidades_a),
            "n_com_estudo": len(estudos),
            "n_verde": n_verde,
            "n_azul": n_azul,
            "unidades": estudos,
            "sem_estudo": [
                {
                    "codigo_uc": u["codigo_uc"],
                    "nome": nomes.get(u["codigo_uc"]) or u["codigo_uc"],
                    "numero": ident.get(u["codigo_uc"], {}).get("numero"),
                    "instalacao": ident.get(u["codigo_uc"], {}).get("instalacao"),
                }
                for u in unidades_a
                if u["codigo_uc"] not in com_estudo
            ],
            "economia": _economia_coletiva(estudos),
        }
    finally:
        con.close()


@app.post("/api/contas-coletivas/{codigo}/estudo")
def calcular_estudo_coletiva(codigo: str) -> dict[str, Any]:
    con = _conectar()
    try:
        existe = con.execute(
            "SELECT 1 FROM conta_coletiva WHERE codigo_uc = ?",
            (codigo,),
        ).fetchone()
        if existe is None:
            raise HTTPException(status_code=404, detail="Conta coletiva não encontrada.")
        unidades_a = con.execute(
            """
            SELECT codigo_uc FROM uc
            WHERE uc_coletiva = ? AND classe_tarifaria = 'A'
            """,
            (codigo,),
        ).fetchall()
    finally:
        con.close()
    if not unidades_a:
        raise HTTPException(
            status_code=422,
            detail="Esta conta coletiva não tem unidades do Grupo A com demanda contratada.",
        )
    _rodar_estudo_lote([u["codigo_uc"] for u in unidades_a])  # todas as UCs A de uma vez
    return obter_estudo_coletiva(codigo)


class TarifaDemandaCorpo(BaseModel):
    normal: float = Field(..., ge=0, description="TUSD demanda (R$/kW)")
    liminar: float = Field(..., ge=0, description="Demanda ociosa, sem ICMS (R$/kW)")
    ultrapassagem: float = Field(..., ge=0, description="Ultrapassagem (R$/kW)")


class TarifaEnergiaCorpo(BaseModel):
    tusd_ponta: float = Field(..., ge=0)
    te_ponta: float = Field(..., ge=0)
    tusd_fp: float = Field(..., ge=0)
    te_fp: float = Field(..., ge=0)


class TarifasCorpo(BaseModel):
    verde_demanda: TarifaDemandaCorpo
    azul_ponta_demanda: TarifaDemandaCorpo
    azul_fp_demanda: TarifaDemandaCorpo
    verde_energia: TarifaEnergiaCorpo
    azul_energia: TarifaEnergiaCorpo


class TarifaVigenciaCorpo(BaseModel):
    valores: TarifasCorpo
    ciclo: str | None = Field(None, max_length=120, description="Rótulo (ex.: REH 2026)")


@app.get("/api/tarifas")
def listar_tarifas() -> dict[str, Any]:
    """Tarifas padrão (planilha v3.2) e vigências cadastradas (mês/ano)."""
    from modulo3.tarifas import COSERN_PLANILHA_V32, tarifas_para_dict

    _, tarifas_db = _importar_modulo3()
    con = _conectar_escrita()
    try:
        vigencias = tarifas_db.listar_vigencias(con)
    finally:
        con.close()
    return {
        "padrao": {
            "ciclo": COSERN_PLANILHA_V32.ciclo,
            "valores": tarifas_para_dict(COSERN_PLANILHA_V32),
        },
        "vigencias": vigencias,
    }


@app.put("/api/tarifas/{ano}/{mes}")
def salvar_tarifa(ano: int, mes: int, corpo: TarifaVigenciaCorpo) -> dict[str, Any]:
    """Cadastra/atualiza as tarifas que valem a partir do mês/ano informado."""
    _, tarifas_db = _importar_modulo3()
    con = _conectar_escrita()
    try:
        try:
            tarifas_db.salvar_vigencia(
                con,
                ano,
                mes,
                corpo.valores.model_dump(),
                ciclo=corpo.ciclo,
                fonte="manual",
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"salvo": True, "vigencias": tarifas_db.listar_vigencias(con)}
    finally:
        con.close()


@app.delete("/api/tarifas/{ano}/{mes}")
def excluir_tarifa(ano: int, mes: int) -> dict[str, Any]:
    _, tarifas_db = _importar_modulo3()
    con = _conectar_escrita()
    try:
        if not tarifas_db.excluir_vigencia(con, ano, mes):
            raise HTTPException(status_code=404, detail="Vigência não encontrada.")
        return {"excluido": True, "vigencias": tarifas_db.listar_vigencias(con)}
    finally:
        con.close()


class ImportarAneelParams(BaseModel):
    distribuidora: str = Field("COSERN", min_length=2, max_length=40, description="Sigla (SigAgente)")
    subgrupo: str = Field("A4", min_length=2, max_length=4)
    desde_ano: int = Field(2023, ge=2010, le=2100)
    icms_pct: float = Field(18.0, ge=0, lt=60, description="ICMS (%)")
    pis_cofins_pct: float = Field(5.157, ge=0, lt=30, description="PIS/COFINS efetivo (%)")
    adicional_te_mwh: float = Field(0.0, ge=0, le=500, description="Adicional na TE (R$/MWh)")
    sobrescrever_manuais: bool = False


def _importar_registros_aneel(params: ImportarAneelParams, registros_fn) -> dict[str, Any]:
    _, tarifas_db = _importar_modulo3()
    from modulo3 import tarifas_aneel

    try:
        registros = registros_fn(tarifas_aneel)
        vigencias, avisos = tarifas_aneel.montar_vigencias(
            registros,
            icms=params.icms_pct / 100.0,
            pis_cofins=params.pis_cofins_pct / 100.0,
            adicional_te_mwh=params.adicional_te_mwh,
            desde_ano=params.desde_ano,
        )
    except tarifas_aneel.ErroAneel as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not vigencias:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Nenhuma tarifa completa (Verde/Azul, convencional) encontrada para "
                f"{params.distribuidora.upper()} / {params.subgrupo.upper()}. "
                + " ".join(avisos)
            ).strip(),
        )
    con = _conectar_escrita()
    try:
        resumo = tarifas_aneel.gravar_vigencias(
            con, vigencias, sobrescrever_manuais=params.sobrescrever_manuais
        )
        return {
            **resumo,
            "avisos": avisos,
            "total_aneel": len(vigencias),
            "recalcular_sugerido": bool(resumo["gravadas"]),
            "vigencias": tarifas_db.listar_vigencias(con),
        }
    finally:
        con.close()


@app.post("/api/tarifas/importar-aneel")
def importar_tarifas_aneel(params: ImportarAneelParams) -> dict[str, Any]:
    """Busca as tarifas da distribuidora nos Dados Abertos da ANEEL e grava as vigências.

    Aplica o gross-up de tributos (ICMS e PIS/COFINS) — ver ``modulo3/tarifas_aneel.py``.
    Vigências digitadas manualmente são preservadas, salvo ``sobrescrever_manuais``.
    """
    return _importar_registros_aneel(
        params,
        lambda ta: ta.buscar_registros_api(params.distribuidora, params.subgrupo),
    )


@app.post("/api/tarifas/importar-aneel/csv")
def importar_tarifas_aneel_csv(
    arquivo: UploadFile = File(..., description="CSV 'tarifas-homologadas-distribuidoras-energia-eletrica'"),
    distribuidora: str = "COSERN",
    subgrupo: str = "A4",
    desde_ano: int = 2023,
    icms_pct: float = 18.0,
    pis_cofins_pct: float = 5.157,
    adicional_te_mwh: float = 0.0,
    sobrescrever_manuais: bool = False,
) -> dict[str, Any]:
    """Mesma importação, a partir do CSV baixado manualmente (rede corporativa sem acesso à ANEEL)."""
    try:
        params = ImportarAneelParams(
            distribuidora=distribuidora,
            subgrupo=subgrupo,
            desde_ano=desde_ano,
            icms_pct=icms_pct,
            pis_cofins_pct=pis_cofins_pct,
            adicional_te_mwh=adicional_te_mwh,
            sobrescrever_manuais=sobrescrever_manuais,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    conteudo = arquivo.file.read(150 * 1024 * 1024 + 1)
    if len(conteudo) > 150 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Arquivo CSV grande demais (máx. 150 MB).")
    return _importar_registros_aneel(
        params,
        lambda ta: ta.ler_registros_csv(conteudo, params.distribuidora, params.subgrupo),
    )


@app.post("/api/estudos/recalcular")
def recalcular_todos_estudos() -> dict[str, Any]:
    """Refaz o estudo de todas as UCs Grupo A (ex.: depois de mudar tarifas)."""
    engine, _ = _importar_modulo3()
    out = engine.processar(_BANCO)
    return {
        "linhas": int(len(out)),
        "ucs": int(out["codigo_uc"].nunique()) if len(out) else 0,
    }


class IngestaoApiSelecaoCorpo(BaseModel):
    codigos_uc: list[str] = Field(default_factory=list)
    conta_coletiva: str | None = None
    limite: int | None = Field(None, ge=1, le=5000)
    somente_sem_detalhe: bool = False
    atualizar_listagem: bool = True


class IngestaoApiCorpo(BaseModel):
    usuario: str = Field(..., min_length=1, description="CPF/CNPJ do portal Cosern")
    senha: str = Field(..., min_length=1)
    modo: Literal["listagem", "completo", "selecionado"] = "listagem"
    selecao: IngestaoApiSelecaoCorpo | None = None


@app.post("/api/ingestao/pdf")
async def ingestao_pdf(
    arquivos: list[UploadFile] = File(...),
    gerar_relatorio: bool = Form(False),
    reprocessar: bool = Form(False),
) -> dict[str, Any]:
    """Envia PDF(s) de fatura e extrai (Módulo 1B).

    - ``gerar_relatorio=false`` (padrão): aplica o modo "substituir" direto.
    - ``gerar_relatorio=true``: para em ``aguardando_decisao`` com o relatório de
      diferenças; a escolha do modo é feita em ``/api/ingestao/jobs/{id}/aplicar``.
    - ``reprocessar=true``: ignora o registro de PDFs já ingeridos (SHA-256).
    """
    if not arquivos:
        raise HTTPException(status_code=400, detail="Envie ao menos um arquivo PDF.")
    lote: list[tuple[str, bytes]] = []
    for up in arquivos:
        nome = up.filename or "fatura.pdf"
        if not nome.lower().endswith(".pdf"):
            raise HTTPException(
                status_code=400,
                detail=f"Arquivo não é PDF: {nome}",
            )
        conteudo = await up.read()
        if conteudo:
            lote.append((nome, conteudo))
    if not lote:
        raise HTTPException(status_code=400, detail="Arquivos PDF vazios.")
    try:
        job_id = ingestao_servico.iniciar_pdf_em_thread(
            lote,
            gerar_relatorio=gerar_relatorio,
            reprocessar=reprocessar,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"job_id": job_id, "mensagem": "Ingestão PDF iniciada."}


class IngestaoPdfAplicarCorpo(BaseModel):
    modo: Literal["ignorar", "preencher", "substituir"]


@app.post("/api/ingestao/jobs/{job_id}/aplicar")
def ingestao_pdf_aplicar(job_id: str, corpo: IngestaoPdfAplicarCorpo) -> dict[str, Any]:
    """Aplica o modo escolhido ao relatório pendente de um job PDF."""
    try:
        job = ingestao_servico.aplicar_pdf_job(job_id, corpo.modo)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Job não encontrado.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return job.to_dict()


@app.post("/api/ingestao/jobs/{job_id}/cancelar")
def ingestao_pdf_cancelar(job_id: str) -> dict[str, Any]:
    """Descarta o relatório pendente sem alterar nada."""
    try:
        job = ingestao_servico.cancelar_pdf_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Job não encontrado.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return job.to_dict()


@app.get("/api/ingestao/api/candidatos")
def ingestao_api_candidatos(
    conta_coletiva: str | None = None,
    somente_sem_detalhe: bool = False,
) -> dict[str, Any]:
    """UCs do banco para montar a seleção de detalhamento API."""
    con = _conectar()
    try:
        coletivas = con.execute(
            """
            SELECT codigo_uc AS id, nome_cliente AS nome
            FROM conta_coletiva
            ORDER BY nome_cliente COLLATE NOCASE, codigo_uc
            """
        ).fetchall()
        sql = """
            SELECT
                v.codigo_uc AS id,
                v.nome_cliente AS nome,
                v.instalacao,
                v.uc_coletiva,
                v.status,
                v.classe_tarifaria,
                COALESCE(a.n, 0) + COALESCE(b.n, 0) AS meses_api,
                CASE
                    WHEN COALESCE(a.n, 0) + COALESCE(b.n, 0) > 0
                      OR c.codigo_uc IS NOT NULL
                    THEN 1
                    ELSE 0
                END AS tem_detalhe_api
            FROM v_uc v
            LEFT JOIN (
                SELECT codigo_uc, COUNT(*) AS n
                FROM consumo_a_mensal
                GROUP BY codigo_uc
            ) a ON a.codigo_uc = v.codigo_uc
            LEFT JOIN (
                SELECT codigo_uc, COUNT(*) AS n
                FROM consumo_b
                GROUP BY codigo_uc
            ) b ON b.codigo_uc = v.codigo_uc
            LEFT JOIN uc_cadastro c ON c.codigo_uc = v.codigo_uc
            WHERE 1=1
        """
        params: list[Any] = []
        if conta_coletiva:
            sql += " AND v.uc_coletiva = ?"
            params.append(conta_coletiva)
        if somente_sem_detalhe:
            sql += """
                AND COALESCE(a.n, 0) + COALESCE(b.n, 0) = 0
                AND c.codigo_uc IS NULL
            """
        sql += " ORDER BY v.nome_cliente COLLATE NOCASE, v.codigo_uc"
        linhas_cand = con.execute(sql, params).fetchall()
        ident = _mapa_identificacao_uc(con, [r["id"] for r in linhas_cand])
        unidades = [
            {
                "id": r["id"],
                "numero": ident.get(r["id"], {}).get("numero") or r["id"],
                "numero_secundario": ident.get(r["id"], {}).get("numero_secundario"),
                "nome": r["nome"] or r["id"],
                "instalacao": r["instalacao"],
                "uc_coletiva": r["uc_coletiva"],
                "status": r["status"],
                "classe_tarifaria": r["classe_tarifaria"],
                "meses_api": int(r["meses_api"]),
                "tem_detalhe_api": bool(r["tem_detalhe_api"]),
            }
            for r in linhas_cand
        ]
        return {
            "coletivas": [
                {"id": r["id"], "nome": r["nome"] or r["id"]} for r in coletivas
            ],
            "unidades": unidades,
        }
    finally:
        con.close()


@app.post("/api/ingestao/api")
def ingestao_api(corpo: IngestaoApiCorpo) -> dict[str, Any]:
    """Dispara ingestão Cosern (Módulo 1) em segundo plano."""
    selecao = None
    if corpo.modo == "selecionado":
        raw = corpo.selecao or IngestaoApiSelecaoCorpo()
        selecao = ingestao_servico.SelecaoIngestaoApi(
            codigos_uc=list(raw.codigos_uc),
            conta_coletiva=raw.conta_coletiva,
            limite=raw.limite,
            somente_sem_detalhe=raw.somente_sem_detalhe,
            atualizar_listagem=raw.atualizar_listagem,
        )
        if (
            not selecao.codigos_uc
            and not selecao.conta_coletiva
            and selecao.limite is None
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    "Modo selecionado: informe UCs, uma conta coletiva "
                    "ou um limite de quantidade."
                ),
            )
    job_id = ingestao_servico.iniciar_api_em_thread(
        corpo.usuario,
        corpo.senha,
        corpo.modo,
        selecao,
    )
    return {"job_id": job_id, "mensagem": "Ingestão API iniciada."}


@app.get("/api/ingestao/pdf/diagnostico")
def ingestao_pdf_diagnostico() -> dict[str, Any]:
    """Resumo da última carga PDF e do estado no disco/banco."""
    return ingestao_servico.diagnostico_pdf()


@app.get("/api/ingestao/jobs")
def ingestao_listar_jobs(limite: int = 40) -> list[dict[str, Any]]:
    limite = max(1, min(limite, 100))
    return ingestao_servico.listar_historico_jobs(limite)


@app.get("/api/ingestao/jobs/ativo")
def ingestao_job_ativo() -> dict[str, Any]:
    job = ingestao_servico.job_em_andamento()
    if job is None:
        return {"ativo": False, "job": None}
    return {"ativo": True, "job": job.to_dict()}


@app.get("/api/ingestao/jobs/ultimo")
def ingestao_ultimo_job() -> dict[str, Any]:
    job = ingestao_servico.ultimo_job()
    if job is None:
        return {"job": None}
    return {"job": job.to_dict()}


@app.get("/api/ingestao/jobs/{job_id}")
def ingestao_status_job(job_id: str) -> dict[str, Any]:
    job = ingestao_servico.obter_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    return job.to_dict()



# ---------------------------------------------------------------------------
# Frontend (build do modulo4) servido pela própria API — uma porta só na rede
# ---------------------------------------------------------------------------

_DIST = Path(os.environ.get("DEMANDA_FRONTEND_DIST") or _MODULO2.parent / "modulo4" / "dist")


@app.get("/api/frontend/info")
def frontend_info() -> dict[str, Any]:
    """Identifica o build estático servido na porta 8000 (mesmo na rede e em localhost:8000)."""
    pasta = _DIST.resolve()
    index = _DIST / "index.html"
    if not index.is_file():
        return {"disponivel": False, "pasta": str(pasta)}
    texto = index.read_text(encoding="utf-8")
    match = re.search(r'src="/assets/(index-[^"]+\.js)"', texto)
    stat = index.stat()
    return {
        "disponivel": True,
        "pasta": str(pasta),
        "bundle_js": match.group(1) if match else None,
        "index_atualizado_em": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        .replace(microsecond=0)
        .isoformat(),
    }


if (_DIST / "index.html").is_file():

    def _resposta_frontend(arquivo: Path) -> FileResponse:
        """index.html sem cache (SPA); assets com hash podem ficar em cache longo."""
        raiz = _DIST.resolve()
        try:
            rel = arquivo.resolve().relative_to(raiz).as_posix()
        except ValueError:
            rel = arquivo.name
        if rel == "index.html":
            headers = {"Cache-Control": "no-cache"}
        elif rel.startswith("assets/"):
            headers = {"Cache-Control": "public, max-age=31536000, immutable"}
        else:
            headers = {"Cache-Control": "no-cache"}
        return FileResponse(arquivo, headers=headers)

    @app.get("/{caminho:path}", include_in_schema=False)
    def _frontend(caminho: str) -> FileResponse:
        if caminho == "api" or caminho.startswith("api/"):
            raise HTTPException(status_code=404, detail="Rota não encontrada.")
        raiz = _DIST.resolve()
        alvo = (raiz / caminho).resolve()
        if caminho and alvo.is_file() and raiz in alvo.parents:
            return _resposta_frontend(alvo)
        return _resposta_frontend(raiz / "index.html")  # rotas do React Router
