"""
Carga dos JSON do Modulo 1B (faturas em PDF) no SQLite.

O Modulo 1B grava um arquivo por instalacao, no mesmo formato de secoes do
Modulo 1 (dadosAtiva / dadosDemanda / dadosMontante), acrescido de campos que
so existem na DANFE.

A ligacao com a UC e feita pela instalacao: o JSON traz ``instalacao`` com 10
digitos, igual a coluna ``uc.instalacao`` vinda da listagem da API.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import db, parsers
from .demanda_contratada_inferencia import recalcular_inferencia_pdf
from .uc_nome import sanitizar_nome_local

logger = logging.getLogger(__name__)

_MODULO2_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _MODULO2_DIR.parent
DEFAULT_ENTRADA_PDF = (
    _REPO_ROOT / "modulo1b" / "data" / "output" / "json" / "faturas_pdf"
)


def _chave_instalacao(valor: Any) -> str:
    """Normaliza para comparacao: so digitos, sem zeros a esquerda."""
    texto = "".join(ch for ch in str(valor or "") if ch.isdigit())
    return texto.lstrip("0")


def mapa_instalacao_para_uc(con: sqlite3.Connection) -> dict[str, str]:
    """
    Mapa instalacao/UC para codigo_uc canonico.

    Nao indexa codigo_uc pela forma sem zeros a esquerda: isso gerava centenas
    de colisoes (duas UCs diferentes com o mesmo sufixo numerico).
    """
    mapa: dict[str, str] = {}
    for row in con.execute("SELECT codigo_uc, instalacao FROM uc"):
        codigo = row["codigo_uc"]
        if codigo:
            mapa[str(codigo).strip()] = codigo
        inst = row["instalacao"]
        if inst:
            texto = str(inst).strip()
            mapa[texto] = codigo
            chave = _chave_instalacao(texto)
            if chave:
                mapa.setdefault(chave, codigo)
    return mapa


def _resolver_por_medidor(
    con: sqlite3.Connection,
    hist: Mapping[str, Any],
) -> str | None:
    """Quando o PDF traz NF/UC errada no cabeçalho, amarra pelo número do medidor."""
    medidor = parsers.texto(hist.get("numeroMedidor"))
    if not medidor:
        return None
    row = con.execute(
        "SELECT codigo_uc FROM uc WHERE medidor = ? LIMIT 2",
        (medidor,),
    ).fetchall()
    if len(row) == 1:
        return row[0]["codigo_uc"]
    rows = con.execute(
        """
        SELECT codigo_uc, COUNT(*) AS n
        FROM consumo_pdf_resumo
        WHERE numero_medidor = ?
        GROUP BY codigo_uc
        ORDER BY n DESC
        """,
        (medidor,),
    ).fetchall()
    if len(rows) == 1:
        return rows[0]["codigo_uc"]
    if rows and rows[0]["n"] > (rows[1]["n"] if len(rows) > 1 else 0):
        return rows[0]["codigo_uc"]
    return None


def _instalacao_por_medidor(
    con: sqlite3.Connection,
    hist: Mapping[str, Any],
) -> str | None:
    medidor = parsers.texto(hist.get("numeroMedidor"))
    if not medidor:
        return None
    row = con.execute(
        """
        SELECT instalacao
        FROM consumo_pdf_resumo
        WHERE numero_medidor = ?
        ORDER BY data_ingestao DESC
        LIMIT 1
        """,
        (medidor,),
    ).fetchone()
    return None if row is None else row["instalacao"]


def _resolver_codigo_uc(
    con: sqlite3.Connection,
    mapa: dict[str, str],
    instalacao: str,
    hist: Mapping[str, Any],
    arquivo_stem: str,
) -> str | None:
    candidatos = (
        instalacao,
        hist.get("numeroUc"),
        hist.get("numero_uc"),
        arquivo_stem,
    )
    for candidato in candidatos:
        chave = _chave_instalacao(candidato)
        if chave and chave in mapa:
            return mapa[chave]
    numero_uc = str(hist.get("numeroUc") or hist.get("numero_uc") or "").strip()
    if numero_uc:
        row = con.execute(
            "SELECT codigo_uc FROM uc WHERE codigo_uc = ?",
            (numero_uc,),
        ).fetchone()
        if row is not None:
            return row["codigo_uc"]

    inst_txt = str(instalacao or "").strip()
    if inst_txt:
        row = con.execute(
            "SELECT codigo_uc FROM uc WHERE instalacao = ?",
            (inst_txt,),
        ).fetchone()
        if row is not None:
            return row["codigo_uc"]

    stem = str(arquivo_stem or "").strip()
    if stem:
        row = con.execute(
            "SELECT codigo_uc FROM uc WHERE codigo_uc = ? OR instalacao = ?",
            (stem, stem),
        ).fetchone()
        if row is not None:
            return row["codigo_uc"]

    por_medidor = _resolver_por_medidor(con, hist)
    if por_medidor:
        return por_medidor
    return None


def _por_mes(registros: Any) -> dict[tuple[int, int], dict[str, Any]]:
    """
    Indexa por (ano, mes). Diferente do Grupo A da API, o PDF ja traz uma
    linha por competencia, entao nao ha faixas ponta/fora-ponta para fundir.
    """
    saida: dict[tuple[int, int], dict[str, Any]] = {}
    for item in registros or []:
        if not isinstance(item, Mapping):
            continue
        ano = parsers.inteiro(item.get("ano"))
        mes = parsers.inteiro(item.get("mes"))
        if ano is None or mes is None:
            continue
        saida[(ano, mes)] = dict(item)
    return saida


def _arquivos(pasta: Path) -> list[Path]:
    if not pasta.is_dir():
        return []
    return sorted(pasta.glob("*.json"))


def _linha_consumo(
    codigo_uc: str,
    instalacao: str,
    ano: int,
    mes: int,
    ativa: Mapping[str, Any],
    reativa: Mapping[str, Any],
    demanda: Mapping[str, Any],
    montante: Mapping[str, Any],
) -> tuple:
    base = ativa or montante or demanda or {}
    return (
        codigo_uc,
        ano,
        mes,
        instalacao,
        base.get("numDocCalculo"),
        base.get("dataCalculo"),
        parsers.inteiro(base.get("diaFat")),
        parsers.data_iso(base.get("dataInicioFaixaValida")),
        parsers.data_iso(base.get("dataFimFaixaValida")),
        parsers.num(ativa.get("valorP")),
        parsers.num(ativa.get("valorFP")),
        parsers.num(ativa.get("medidaP")),
        parsers.num(ativa.get("medidaFP")),
        parsers.num(reativa.get("valorP")),
        parsers.num(reativa.get("valorFP")),
        parsers.num(demanda.get("valorP")),
        parsers.num(demanda.get("valorFP")),
        parsers.num(demanda.get("contratadaP")),
        parsers.num(demanda.get("contratadaFP")),
        parsers.num(demanda.get("faturadaP")),
        parsers.num(demanda.get("faturadaFP")),
        parsers.num(demanda.get("ociosaP")),
        parsers.num(demanda.get("ociosaFP")),
        parsers.num(demanda.get("ultrapassagemP")),
        parsers.num(demanda.get("ultrapassagemFP")),
        parsers.texto(demanda.get("modalidade")),
        parsers.num(montante.get("demAtivP")),
        parsers.num(montante.get("demAtivFP")),
        parsers.num(montante.get("demReatP")),
        parsers.num(montante.get("demReatFP")),
        parsers.num(montante.get("demUltrapaP")),
        parsers.num(montante.get("demUltrapaFP")),
        parsers.num(montante.get("ativaP_TU")),
        parsers.num(montante.get("ativaP_TE")),
        parsers.num(montante.get("ativaFP_TU")),
        parsers.num(montante.get("ativaFP_TE")),
        parsers.num(montante.get("totalMontante")),
        parsers.data_iso(montante.get("dataVencimento")),
        parsers.texto(montante.get("bandeiraTarifaria")),
    )


_SQL_CONSUMO = """
INSERT OR REPLACE INTO consumo_pdf_mensal (
    codigo_uc, ano, mes, instalacao, num_doc_calculo, data_calculo, dia_fat,
    data_inicio_faixa, data_fim_faixa,
    consumo_ativa_p, consumo_ativa_fp, consumo_medido_p, consumo_medido_fp,
    consumo_reativa_p, consumo_reativa_fp,
    demanda_medida_p, demanda_medida_fp,
    demanda_contratada_p, demanda_contratada_fp,
    demanda_faturada_p, demanda_faturada_fp,
    demanda_ociosa_p, demanda_ociosa_fp, demanda_ultrapassagem_p, demanda_ultrapassagem_fp, modalidade,
    dem_ativ_p, dem_ativ_fp, dem_reat_p, dem_reat_fp, dem_ultrap_p, dem_ultrap_fp,
    ativa_p_tu, ativa_p_te, ativa_fp_tu, ativa_fp_te,
    total_montante, data_vencimento, bandeira_tarifaria
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

_SQL_RESUMO = """
INSERT OR REPLACE INTO consumo_pdf_resumo (
    codigo_uc, instalacao, conta_coletiva, numero_uc, codigo_cliente, nome_cliente, numero_medidor,
    grupo, sub_grupo, modalidade_uc, tipo_fornecimento, classificacao_desc,
    endereco, nome_local, bairro, cep, cnpj_mascarado, qtd_faturas, data_ingestao
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

_SQL_FATURA = """
INSERT OR REPLACE INTO fatura_pdf (
    codigo_uc, ano, mes, instalacao, mes_referencia, nota_fiscal, serie_nf,
    chave_acesso, protocolo_autorizacao, data_emissao, data_vencimento,
    valor_total, total_itens_fatura, bandeira_tarifaria, grupo, classificacao,
    documento_pagamento, conta_coletiva, numero_medidor, dias_faturados,
    leitura_anterior, leitura_atual, proxima_leitura,
    pis_valor, cofins_valor, icms_valor, arquivo_origem, pagina, campos_json
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""


def _linha_fatura(codigo_uc: str, instalacao: str, fatura: Mapping[str, Any]) -> tuple | None:
    ano = parsers.inteiro(fatura.get("ano"))
    mes = parsers.inteiro(fatura.get("mes"))
    if ano is None or mes is None:
        return None

    return (
        codigo_uc,
        ano,
        mes,
        instalacao,
        parsers.texto(fatura.get("mes_referencia")),
        parsers.texto(fatura.get("nota_fiscal")),
        parsers.texto(fatura.get("serie_nf")),
        parsers.texto(fatura.get("chave_acesso")),
        parsers.texto(fatura.get("protocolo_autorizacao")),
        parsers.data_iso(fatura.get("data_emissao")),
        parsers.data_iso(fatura.get("data_vencimento")),
        parsers.num(fatura.get("valor_total")),
        parsers.num(fatura.get("total_itens_fatura")),
        parsers.texto(fatura.get("bandeira_tarifaria")),
        parsers.texto(fatura.get("grupo")),
        parsers.texto(fatura.get("classificacao")),
        parsers.texto(fatura.get("documento_pagamento")),
        parsers.texto(fatura.get("conta_coletiva")),
        parsers.texto(fatura.get("numero_medidor")),
        parsers.inteiro(fatura.get("dias_faturados")),
        parsers.data_iso(fatura.get("leitura_anterior")),
        parsers.data_iso(fatura.get("leitura_atual")),
        parsers.data_iso(fatura.get("proxima_leitura")),
        parsers.num(fatura.get("pis_valor")),
        parsers.num(fatura.get("cofins_valor")),
        parsers.num(fatura.get("icms_valor")),
        parsers.texto(fatura.get("arquivo_origem")),
        parsers.inteiro(fatura.get("pagina")),
        # Nada se perde: o registro inteiro do PDF fica preservado aqui.
        json.dumps(
            {k: v for k, v in fatura.items() if v not in (None, "")},
            ensure_ascii=False,
        ),
    )


def carregar_consumo_pdf(
    con: sqlite3.Connection,
    entrada: Path | str = DEFAULT_ENTRADA_PDF,
) -> dict[str, int]:
    pasta = Path(entrada)
    arquivos = _arquivos(pasta)
    if not arquivos:
        logger.info("Sem JSON de PDF em %s.", pasta)
        return {
            "instalacoes": 0,
            "meses": 0,
            "faturas": 0,
            "sem_uc": 0,
            "sem_uc_instalacoes": [],
        }

    mapa = mapa_instalacao_para_uc(con)
    linhas_consumo: list[tuple] = []
    linhas_resumo: list[tuple] = []
    linhas_fatura: list[tuple] = []
    sem_uc: list[str] = []

    for arquivo in arquivos:
        try:
            payload = json.loads(arquivo.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            logger.exception("JSON de PDF ilegivel: %s", arquivo)
            continue
        if not isinstance(payload, Mapping):
            continue

        hist = payload.get("dadosHistorico") or {}
        ger = payload.get("dadosGerais") or {}
        instalacao = str(hist.get("instalacao") or arquivo.stem)
        inst_medidor = _instalacao_por_medidor(con, hist)
        if inst_medidor:
            instalacao = inst_medidor

        codigo_uc = _resolver_codigo_uc(
            con, mapa, instalacao, hist, arquivo.stem
        )
        if not codigo_uc:
            sem_uc.append(instalacao)
            continue

        ativa = _por_mes(payload.get("dadosAtiva"))
        reativa = _por_mes(payload.get("dadosReativa"))
        demanda = _por_mes(payload.get("dadosDemanda"))
        montante = _por_mes(payload.get("dadosMontante"))

        for ano, mes in sorted(set(ativa) | set(demanda) | set(montante)):
            linhas_consumo.append(
                _linha_consumo(
                    codigo_uc,
                    instalacao,
                    ano,
                    mes,
                    ativa.get((ano, mes), {}),
                    reativa.get((ano, mes), {}),
                    demanda.get((ano, mes), {}),
                    montante.get((ano, mes), {}),
                )
            )

        for fatura in payload.get("faturasPdf") or []:
            if not isinstance(fatura, Mapping):
                continue
            linha = _linha_fatura(codigo_uc, instalacao, fatura)
            if linha:
                linhas_fatura.append(linha)

        nome_local = sanitizar_nome_local(ger.get("nomeLocal"))
        linhas_resumo.append(
            (
                codigo_uc,
                instalacao,
                parsers.texto(hist.get("contaColetiva")),
                parsers.texto(hist.get("numeroUc")),
                parsers.texto(hist.get("numParceiro")),
                parsers.texto(hist.get("nomeCliente")),
                parsers.texto(hist.get("numeroMedidor")),
                parsers.texto(ger.get("grupo")),
                parsers.texto(ger.get("subGrupo")),
                parsers.texto(ger.get("modalidadeUc")),
                parsers.texto(ger.get("tipoFornecimento")),
                parsers.texto(ger.get("classificacaoDescricao")),
                parsers.texto(ger.get("endereco")),
                nome_local,
                parsers.texto(ger.get("bairro")),
                parsers.texto(ger.get("cep")),
                parsers.texto(ger.get("cnpjTomadorMascarado")),
                parsers.inteiro(hist.get("qtdFaturas")),
                parsers.texto(payload.get("dataIngestao")),
            )
        )

    con.executemany(_SQL_RESUMO, linhas_resumo)
    con.executemany(_SQL_CONSUMO, linhas_consumo)
    con.executemany(_SQL_FATURA, linhas_fatura)
    recalcular_inferencia_pdf(con)

    if sem_uc:
        logger.warning(
            "PDF sem UC correspondente na listagem da API: %d instalacao(oes). Ex.: %s",
            len(sem_uc),
            ", ".join(sem_uc[:5]),
        )

    sem_uc_unicas = sorted(set(sem_uc))
    resumo = {
        "instalacoes": len(linhas_resumo),
        "meses": len(linhas_consumo),
        "faturas": len(linhas_fatura),
        "sem_uc": len(sem_uc_unicas),
        "sem_uc_instalacoes": sem_uc_unicas,
    }
    logger.info("Consumo PDF: %s", resumo)
    return resumo
