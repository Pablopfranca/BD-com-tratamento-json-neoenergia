"""
Neoenergia / COSERN — Modulo 2 (tratamento + SQLite).

Le os JSON do Modulo 1 e grava um banco relacional para o Modulo 3.
Nao depende do codigo do Modulo 1.

Execucao (na raiz do repositorio local):

    python -m modulo2.tratamento
    python -m modulo2.tratamento --entrada modulo1/data/output --banco modulo2/data/neoenergia.sqlite
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from . import conciliacao, db, parsers, pdf_loader, qualidade_demanda

logger = logging.getLogger(__name__)

_MODULO2_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _MODULO2_DIR.parent
_DEFAULT_ENTRADA = _REPO_ROOT / "modulo1" / "data" / "output"
_DEFAULT_ENTRADA_PDF = pdf_loader.DEFAULT_ENTRADA_PDF
_DEFAULT_BANCO = _MODULO2_DIR / "data" / "neoenergia.sqlite"

_LISTAGEM = ("ucs_payload_bruto.json", "listagem_ucs.json")
_PASTAS = {
    "cadastro": ("json/cadastro", "historico_bruto/cadastro"),
    "faturas": ("json/faturas", "historico_bruto/faturas"),
    "consumo_a": ("json/consumo_grupo_a", "historico_bruto/consumos_grupo_a"),
    "consumo_b": ("json/consumo_grupo_b", "historico_bruto/consumos_grupo_b"),
}


def _ler_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _pasta(entrada: Path, chaves: tuple[str, ...]) -> Path | None:
    for rel in chaves:
        candidato = entrada / rel
        if candidato.is_dir():
            return candidato
    return None


def _arquivos(pasta: Path | None) -> list[Path]:
    if pasta is None:
        return []
    return sorted(pasta.glob("*.json"))


def _achar_listagem(entrada: Path) -> Path | None:
    for nome in _LISTAGEM:
        candidato = entrada / nome
        if candidato.is_file():
            return candidato
    return None


def _payload_util(payload: Any) -> bool:
    if not isinstance(payload, Mapping):
        return bool(payload)
    for chave, valor in payload.items():
        if chave in {"e_resultado", "retorno"}:
            continue
        if valor not in (None, "", [], {}):
            return True
    return False


# ---------------------------------------------------------------------------
# Listagem
# ---------------------------------------------------------------------------


def carregar_listagem(con: sqlite3.Connection, entrada: Path) -> tuple[int, int]:
    arquivo = _achar_listagem(entrada)
    if arquivo is None:
        logger.warning("Listagem nao encontrada em %s.", entrada)
        return 0, 0

    registros = _ler_json(arquivo).get("ucs") or []
    coletivas: list[tuple] = []
    unidades: list[tuple] = []

    for item in registros:
        if not isinstance(item, Mapping):
            continue
        codigo = str(item.get("uc") or "").strip()
        if not codigo:
            continue
        local = parsers.endereco_listagem(item.get("local"), "end_")
        entrega = parsers.endereco_listagem(item.get("enderecoEntrega"), "end_entrega_")
        comum = (
            codigo,
            item.get("codigoUcAneel"),
            item.get("nomeCliente"),
            item.get("instalacao"),
            item.get("contrato"),
            parsers.data_iso(item.get("dt_inicio")),
            parsers.data_iso(item.get("dt_fim")),
            item.get("medidor"),
            local["end_logradouro"],
            local["end_bairro"],
            local["end_municipio"],
            local["end_cep"],
            local["end_uf"],
        )
        if parsers.flag_x(item.get("indCCColetiva")):
            coletivas.append(comum)
            continue
        grupo = str(item.get("grupoTensao") or "").strip().upper() or None
        optante = parsers.flag_x(item.get("bOptante"))
        unidades.append(
            comum
            + (
                item.get("status"),
                grupo,
                optante,
                parsers.classe_tarifaria(grupo, optante),
                1 if (grupo == "A" or optante) else 0,
                item.get("ucColetiva") or None,
                item.get("isGrupo"),
                item.get("nomeGrupo"),
                parsers.flag_x(item.get("indMaisUcs")),
                entrega["end_entrega_logradouro"],
                entrega["end_entrega_bairro"],
                entrega["end_entrega_municipio"],
                entrega["end_entrega_cep"],
                entrega["end_entrega_uf"],
            )
        )

    con.executemany(
        """
        INSERT INTO conta_coletiva (
            codigo_uc, codigo_uc_aneel, nome_cliente, instalacao, contrato,
            dt_inicio, dt_fim, medidor,
            end_logradouro, end_bairro, end_municipio, end_cep, end_uf
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(codigo_uc) DO UPDATE SET
            codigo_uc_aneel = excluded.codigo_uc_aneel,
            nome_cliente = excluded.nome_cliente,
            instalacao = excluded.instalacao,
            contrato = excluded.contrato,
            dt_inicio = excluded.dt_inicio,
            dt_fim = excluded.dt_fim,
            medidor = excluded.medidor,
            end_logradouro = excluded.end_logradouro,
            end_bairro = excluded.end_bairro,
            end_municipio = excluded.end_municipio,
            end_cep = excluded.end_cep,
            end_uf = excluded.end_uf
        """,
        coletivas,
    )
    conhecidas = {linha[0] for linha in coletivas}
    for linha in unidades:
        ref = linha[18]  # uc_coletiva (depois de classe_tarifaria e historico_via_grupo_a)
        if ref and ref not in conhecidas:
            con.execute(
                "INSERT OR IGNORE INTO conta_coletiva (codigo_uc) VALUES (?)",
                (ref,),
            )
            conhecidas.add(ref)
    con.executemany(
        """
        INSERT INTO uc (
            codigo_uc, codigo_uc_aneel, nome_cliente, instalacao, contrato,
            dt_inicio, dt_fim, medidor,
            end_logradouro, end_bairro, end_municipio, end_cep, end_uf,
            status, grupo_tensao, b_optante, classe_tarifaria, historico_via_grupo_a, uc_coletiva,
            is_grupo, nome_grupo, ind_mais_ucs,
            end_entrega_logradouro, end_entrega_bairro, end_entrega_municipio,
            end_entrega_cep, end_entrega_uf
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(codigo_uc) DO UPDATE SET
            codigo_uc_aneel = excluded.codigo_uc_aneel,
            nome_cliente = excluded.nome_cliente,
            instalacao = excluded.instalacao,
            contrato = excluded.contrato,
            dt_inicio = excluded.dt_inicio,
            dt_fim = excluded.dt_fim,
            medidor = excluded.medidor,
            end_logradouro = excluded.end_logradouro,
            end_bairro = excluded.end_bairro,
            end_municipio = excluded.end_municipio,
            end_cep = excluded.end_cep,
            end_uf = excluded.end_uf,
            status = excluded.status,
            grupo_tensao = excluded.grupo_tensao,
            b_optante = excluded.b_optante,
            classe_tarifaria = excluded.classe_tarifaria,
            historico_via_grupo_a = excluded.historico_via_grupo_a,
            uc_coletiva = excluded.uc_coletiva,
            is_grupo = excluded.is_grupo,
            nome_grupo = excluded.nome_grupo,
            ind_mais_ucs = excluded.ind_mais_ucs,
            end_entrega_logradouro = excluded.end_entrega_logradouro,
            end_entrega_bairro = excluded.end_entrega_bairro,
            end_entrega_municipio = excluded.end_entrega_municipio,
            end_entrega_cep = excluded.end_entrega_cep,
            end_entrega_uf = excluded.end_entrega_uf
        """,
        unidades,
    )
    logger.info("Listagem: %s coletivas, %s UCs.", len(coletivas), len(unidades))
    return len(coletivas), len(unidades)


# ---------------------------------------------------------------------------
# Cadastro
# ---------------------------------------------------------------------------


def carregar_cadastros(con: sqlite3.Connection, entrada: Path) -> int:
    n = 0
    for arquivo in _arquivos(_pasta(entrada, _PASTAS["cadastro"])):
        payload = _ler_json(arquivo)
        if not _payload_util(payload) or not isinstance(payload, Mapping):
            continue
        codigo = arquivo.stem
        db.garantir_uc(con, codigo)
        sit = payload.get("situacao") if isinstance(payload.get("situacao"), Mapping) else {}
        serv = payload.get("servicos") if isinstance(payload.get("servicos"), Mapping) else {}
        car = payload.get("caracteristicas") if isinstance(payload.get("caracteristicas"), Mapping) else {}
        local = payload.get("local") if isinstance(payload.get("local"), Mapping) else {}
        locz = local.get("localizacao") if isinstance(local.get("localizacao"), Mapping) else {}
        entrega = (
            payload.get("enderecoEntrega")
            if isinstance(payload.get("enderecoEntrega"), Mapping)
            else {}
        )
        cli = parsers.cliente_campos(payload.get("cliente"))
        con.execute(
            """
            INSERT OR REPLACE INTO uc_cadastro (
                codigo_uc, codigo_uc_aneel, instalacao, medidor, fase, data_ligacao,
                situacao_codigo, situacao_descricao, situacao_data, carga_instalada,
                cliente_codigo, cliente_nome, cliente_documento, cliente_documento_tipo,
                cliente_email, cliente_telefone, cliente_atualizacao, cliente_nascimento,
                cliente_doc2, cliente_doc2_tipo, cliente_doc2_uf,
                baixa_renda, fatura_email, data_certa, debito_automatico, fatura_braile,
                entrega_alternativa, debitos_vencidos, conta_minima, parcelamento_aberto,
                grande_cliente, irrigacao, fotovoltaico, vip7, espelho,
                micro_mini_geracao, tarifa_branca, mini_micro, utd, carga,
                end_completo, end_tipo_logradouro, end_nome_logradouro, end_numero,
                end_complemento, end_bairro, end_municipio, end_cep, end_uf,
                end_localidade, end_cod_municipio, end_cod_localidade, end_localizacao,
                end_localizacao_codigo, end_localizacao_descricao,
                end_entrega_completo, end_entrega_bairro, end_entrega_municipio,
                end_entrega_cep, end_entrega_uf
            ) VALUES (
                ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
            )
            """,
            (
                codigo,
                parsers.texto(payload.get("codigoUcAneel")),
                parsers.texto(payload.get("instalacao")),
                parsers.texto(payload.get("medidor")),
                parsers.texto(payload.get("fase")),
                parsers.data_iso(payload.get("dataLigacao")),
                sit.get("codigo"),
                sit.get("descricao"),
                parsers.data_iso(sit.get("dataSituacaoUC")),
                parsers.num(sit.get("cargaInstalada")),
                cli.get("cliente_codigo"),
                cli.get("cliente_nome"),
                cli.get("cliente_documento"),
                cli.get("cliente_documento_tipo"),
                cli.get("cliente_email"),
                cli.get("cliente_telefone"),
                cli.get("cliente_atualizacao"),
                cli.get("cliente_nascimento"),
                cli.get("cliente_doc2"),
                cli.get("cliente_doc2_tipo"),
                cli.get("cliente_doc2_uf"),
                parsers.flag_x(serv.get("baixaRenda")),
                parsers.flag_x(serv.get("faturaEmail")),
                parsers.flag_x(serv.get("dataCerta")),
                parsers.flag_x(serv.get("debitoAutomatico")),
                parsers.flag_x(serv.get("faturaBraile")),
                parsers.flag_x(serv.get("entregaAlternativa")),
                parsers.flag_x(serv.get("debitosVencidos")),
                parsers.flag_x(serv.get("contaMinima")),
                parsers.flag_x(serv.get("parcelamentoAbertoUc")),
                parsers.flag_x(car.get("grandeCliente")),
                parsers.flag_x(car.get("irrigacao")),
                parsers.flag_x(car.get("fotovoltaico")),
                parsers.flag_x(car.get("vip7")),
                parsers.flag_x(car.get("espelho")),
                parsers.flag_x(car.get("microMiniGeracaoD")),
                parsers.flag_x(car.get("tarifaBranca")),
                parsers.atomo(payload.get("mini_micro")),
                parsers.atomo(payload.get("utd")),
                parsers.atomo(payload.get("carga")),
                parsers.texto(local.get("endereco")),
                local.get("tipoLogradouro"),
                local.get("nomeLogradouro"),
                local.get("numero"),
                local.get("complementoEndereco"),
                local.get("bairro"),
                local.get("municipio"),
                local.get("cep"),
                local.get("uf"),
                local.get("localidade"),
                local.get("codMunicipio"),
                local.get("codLocalidade"),
                locz.get("sigla") if locz else parsers.texto(local.get("localizacao")),
                locz.get("codigo") if locz else None,
                locz.get("descricao") if locz else None,
                parsers.texto(entrega.get("endereco")),
                entrega.get("bairro"),
                entrega.get("municipio"),
                entrega.get("cep"),
                entrega.get("uf"),
            ),
        )
        con.execute(
            """
            UPDATE uc SET
                codigo_uc_aneel = COALESCE(?, codigo_uc_aneel),
                instalacao = COALESCE(?, instalacao),
                medidor = COALESCE(?, medidor),
                end_logradouro = COALESCE(?, end_logradouro),
                end_bairro = COALESCE(?, end_bairro),
                end_municipio = COALESCE(?, end_municipio),
                end_cep = COALESCE(?, end_cep),
                end_uf = COALESCE(?, end_uf)
            WHERE codigo_uc = ?
            """,
            (
                parsers.texto(payload.get("codigoUcAneel")),
                parsers.texto(payload.get("instalacao")),
                parsers.texto(payload.get("medidor")),
                parsers.texto(local.get("endereco")),
                parsers.texto(local.get("bairro")),
                parsers.texto(local.get("municipio")),
                parsers.texto(local.get("cep")),
                parsers.texto(local.get("uf")),
                codigo,
            ),
        )
        n += 1
    logger.info("Cadastros: %s.", n)
    return n


# ---------------------------------------------------------------------------
# Faturas
# ---------------------------------------------------------------------------


def carregar_faturas(con: sqlite3.Connection, entrada: Path) -> int:
    n_fat = 0
    for arquivo in _arquivos(_pasta(entrada, _PASTAS["faturas"])):
        payload = _ler_json(arquivo)
        if not _payload_util(payload) or not isinstance(payload, Mapping):
            continue
        codigo = arquivo.stem
        db.garantir_uc(con, codigo)
        ent = payload.get("entregaFaturas")
        if isinstance(ent, Mapping):
            con.execute(
                """
                INSERT OR REPLACE INTO fatura_entrega (
                    codigo_uc, tipo_entrega_codigo, tipo_entrega_descricao, endereco_entrega,
                    tipo_arrecadacao_codigo, tipo_arrecadacao_descricao,
                    data_certa_valida, data_vencimento, data_vencimento_rotulo, data_corte
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    codigo,
                    ent.get("codigoTipoEntrega"),
                    ent.get("descricaoTipoEntrega"),
                    ent.get("enderecoEntrega"),
                    ent.get("codigoTipoArrecadacao"),
                    ent.get("descricaoTipoArrecadacao"),
                    parsers.flag_x(ent.get("dataCertaValida")),
                    parsers.data_iso(ent.get("dataVencimento")),
                    parsers.texto(ent.get("dataVencimento")),
                    parsers.data_iso(ent.get("dataCorte")),
                ),
            )
        linhas = []
        for item in payload.get("faturas") or []:
            if not isinstance(item, Mapping):
                continue
            ref = item.get("mesReferencia")
            ano, mes = parsers.ano_mes_de_referencia(ref)
            numero = parsers.texto(item.get("numeroFatura")) or f"{ref}:{item.get('valorEmissao')}"
            tipo_cod, tipo_desc = parsers.codigo_descricao(item.get("tipoFatura"))
            linhas.append(
                (
                    codigo,
                    numero,
                    ref,
                    ano,
                    mes,
                    parsers.data_iso(item.get("dataCompetencia")),
                    tipo_desc or tipo_cod,
                    tipo_cod,
                    parsers.rotulo(item.get("statusFatura")),
                    parsers.rotulo(item.get("origemFatura")),
                    parsers.rotulo(item.get("situacaoComercial")),
                    parsers.rotulo(item.get("grupoTensao")),
                    parsers.rotulo(item.get("tipoArrecadacao")),
                    parsers.rotulo(item.get("tipoEntrega")),
                    parsers.rotulo(item.get("tipoLeitura")),
                    parsers.rotulo(item.get("tipoDoc")),
                    item.get("ucAneel"),
                    parsers.num(item.get("valorEmissao")),
                    parsers.data_iso(item.get("dataCompetencia")),
                    parsers.data_iso(item.get("dataEmissao")),
                    parsers.data_iso(item.get("dataVencimento")),
                    parsers.data_iso(item.get("dataPagamento")),
                    parsers.data_iso(item.get("dataInicioPeriodo")),
                    parsers.data_iso(item.get("dataFimPeriodo")),
                    parsers.flag_x(item.get("emitidoFatAgrupadora")),
                    item.get("nroFatAgrupadora"),
                    parsers.data_iso(item.get("vencFatAgrupada")),
                    parsers.num(item.get("valorFatAgrupada")),
                    item.get("codigoCm"),
                    item.get("numeroBoletoUnico"),
                    item.get("agrupadorContaMinima"),
                    parsers.num(item.get("valorTotalCMAgrupada")),
                    parsers.flag_x(item.get("aceitaPix")),
                )
            )
        con.executemany(
            """
            INSERT OR REPLACE INTO fatura (
                codigo_uc, numero_fatura, mes_referencia, ano, mes, competencia,
                tipo_fatura, tipo_fatura_codigo, status_fatura, origem_fatura,
                situacao_comercial, grupo_tensao, tipo_arrecadacao, tipo_entrega,
                tipo_leitura, tipo_doc, uc_aneel, valor_emissao, data_competencia,
                data_emissao, data_vencimento, data_pagamento, data_inicio_periodo,
                data_fim_periodo, emitido_fat_agrupadora, nro_fat_agrupadora,
                venc_fat_agrupada, valor_fat_agrupada, codigo_cm, numero_boleto_unico,
                agrupador_conta_minima, valor_total_cm_agrupada, aceita_pix
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            linhas,
        )
        n_fat += len(linhas)
    logger.info("Faturas: %s lancamentos.", n_fat)
    return n_fat


# ---------------------------------------------------------------------------
# Consumo B
# ---------------------------------------------------------------------------


def carregar_consumo_b(con: sqlite3.Connection, entrada: Path) -> int:
    n = 0
    for arquivo in _arquivos(_pasta(entrada, _PASTAS["consumo_b"])):
        payload = _ler_json(arquivo)
        if not _payload_util(payload) or not isinstance(payload, Mapping):
            continue
        codigo = arquivo.stem
        db.garantir_uc(con, codigo)
        media = parsers.num(payload.get("mediamensal"))
        if media is not None:
            con.execute(
                "INSERT OR REPLACE INTO consumo_b_resumo (codigo_uc, media_mensal_kwh) VALUES (?,?)",
                (codigo, media),
            )
        linhas = []
        for item in payload.get("historicoConsumo") or []:
            if not isinstance(item, Mapping):
                continue
            ref = item.get("mesReferencia")
            ano, mes = parsers.ano_mes_de_referencia(ref)
            if ano is None or mes is None:
                continue
            inicio = parsers.data_iso(item.get("dataInicioPeriodoCalc"))
            fim = parsers.data_iso(item.get("dataFimPeriodoCalc"))
            linhas.append(
                (
                    codigo,
                    ano,
                    mes,
                    ref,
                    parsers.num(item.get("consumoKw")),
                    parsers.num(item.get("mediadiaria")),
                    parsers.dias_inclusive(inicio, fim),
                    parsers.inteiro(item.get("numeroLeitura")),
                    parsers.rotulo(item.get("tipoLeitura")),
                    parsers.data_iso(item.get("dataLeitura")),
                    parsers.data_iso(item.get("dataProxLeitura")),
                    inicio,
                    fim,
                    parsers.num(item.get("valorFatura")),
                    parsers.data_iso(item.get("dataVencimento")),
                    parsers.data_iso(item.get("dataPagamento")),
                    parsers.texto(item.get("numeroFatura"))
                    or f"{ref}:{item.get('consumoKw')}:{item.get('dataLeitura')}",
                    parsers.rotulo(item.get("situacaoFatura")),
                    parsers.rotulo(item.get("statusFatura")),
                    parsers.rotulo(item.get("origem")),
                    parsers.flag_x(item.get("indicativoCustoDisponibilidade")),
                    parsers.flag_x(item.get("indicativoMedia")),
                    item.get("mensagemDisponibilidadeMedia"),
                )
            )
        con.executemany(
            """
            INSERT OR REPLACE INTO consumo_b (
                codigo_uc, ano, mes, mes_referencia, consumo_kwh, media_diaria_kwh,
                dias_periodo, numero_leitura, tipo_leitura, data_leitura,
                data_prox_leitura, data_inicio_periodo, data_fim_periodo,
                valor_fatura, data_vencimento, data_pagamento, numero_fatura,
                situacao_fatura, status_fatura, origem, custo_disponibilidade,
                indicativo_media, mensagem_media
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            linhas,
        )
        n += len(linhas)
    logger.info("Consumo B: %s lancamentos.", n)
    return n


def atualizar_classe_tarifaria(con: sqlite3.Connection) -> None:
    """Ajusta A vs B_OPTANTE com o subgrupo real do historico Grupo A."""
    for row in con.execute(
        """
        SELECT u.codigo_uc, u.grupo_tensao, u.b_optante, r.sub_grupo
        FROM uc u
        JOIN consumo_a_resumo r ON r.codigo_uc = u.codigo_uc
        """
    ):
        classe = parsers.classe_tarifaria(
            row["grupo_tensao"], row["b_optante"], row["sub_grupo"]
        )
        con.execute(
            "UPDATE uc SET classe_tarifaria = ? WHERE codigo_uc = ?",
            (classe, row["codigo_uc"]),
        )
    totais = dict(
        con.execute(
            "SELECT classe_tarifaria, COUNT(*) FROM uc GROUP BY 1"
        ).fetchall()
    )
    logger.info("Classes tarifarias: %s", totais)


# ---------------------------------------------------------------------------
# Consumo A (fundir ponta / fora-ponta)
# ---------------------------------------------------------------------------


def _por_mes(registros: Any) -> dict[tuple[int, int], dict[str, Any]]:
    grupos: dict[tuple[int, int], list[Mapping[str, Any]]] = defaultdict(list)
    for item in registros or []:
        if not isinstance(item, Mapping):
            continue
        ano = parsers.inteiro(item.get("ano"))
        mes = parsers.inteiro(item.get("mes"))
        if ano is None or mes is None:
            continue
        grupos[(ano, mes)].append(item)
    return {chave: parsers.fundir_faixas(linhas) for chave, linhas in grupos.items()}


def carregar_consumo_a(con: sqlite3.Connection, entrada: Path) -> int:
    n = 0
    for arquivo in _arquivos(_pasta(entrada, _PASTAS["consumo_a"])):
        payload = _ler_json(arquivo)
        if not _payload_util(payload) or not isinstance(payload, Mapping):
            continue
        codigo = arquivo.stem
        db.garantir_uc(con, codigo)

        hist = payload.get("dadosHistorico") if isinstance(payload.get("dadosHistorico"), Mapping) else {}
        ger = payload.get("dadosGerais") if isinstance(payload.get("dadosGerais"), Mapping) else {}
        con.execute(
            """
            INSERT OR REPLACE INTO consumo_a_resumo (
                codigo_uc, instalacao, conta_contrato, codigo_uc_aneel, num_parceiro,
                valor_instalado, total_anual, maior_consumo, menor_consumo, perfil_consumo,
                modalidade, dem_sugerida_ponta, dem_sugerida_fp, categoria, tipo_conta,
                sub_grupo, tensao, modalidade_uc, status_uc
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                codigo,
                hist.get("instalacao"),
                hist.get("contaContrato"),
                hist.get("codigoUcAneel"),
                hist.get("numParceiro"),
                parsers.num(hist.get("valorInstalado")),
                parsers.num(hist.get("totalAnual")),
                parsers.num(hist.get("maiorConsumo")),
                parsers.num(hist.get("menorConsumo")),
                hist.get("perfilConsumo"),
                hist.get("modalidade"),
                hist.get("demSugeridaPonta"),
                hist.get("demSugeridaFP"),
                ger.get("categoria"),
                ger.get("tipoConta"),
                ger.get("subGrupo"),
                ger.get("tensao"),
                ger.get("modalidadeUc"),
                ger.get("statusUc"),
            ),
        )

        ativa = _por_mes(payload.get("dadosAtiva"))
        reativa = _por_mes(payload.get("dadosReativa"))
        demanda = _por_mes(payload.get("dadosDemanda"))
        montante = _por_mes(payload.get("dadosMontante"))
        chaves = set(ativa) | set(reativa) | set(demanda) | set(montante)
        linhas = []
        for ano, mes in sorted(chaves):
            a = ativa.get((ano, mes), {})
            r = reativa.get((ano, mes), {})
            d = demanda.get((ano, mes), {})
            m = montante.get((ano, mes), {})
            linhas.append(
                (
                    codigo,
                    ano,
                    mes,
                    a.get("numDocCalculo") or m.get("numDocCalculo"),
                    a.get("dataCalculo") or m.get("dataCalculo"),
                    parsers.inteiro(a.get("diaFat")),
                    parsers.data_iso(a.get("dataInicioFaixaValida")),
                    parsers.data_iso(a.get("dataFimFaixaValida")),
                    parsers.num(a.get("valorP")),
                    parsers.num(a.get("valorFP")),
                    parsers.num(a.get("consumoAtivoIntermediario")),
                    parsers.num(a.get("consumoAtivoReservado")),
                    parsers.num(r.get("valorP")),
                    parsers.num(r.get("valorFP")),
                    parsers.num(r.get("consumoReativoReservado")),
                    parsers.num(d.get("valorP")),
                    parsers.num(d.get("valorFP")),
                    parsers.num(d.get("contratadaP")),
                    parsers.num(d.get("contratadaFP")),
                    parsers.num(m.get("reativoP")),
                    parsers.num(m.get("reativoFP")),
                    parsers.num(m.get("reativoTotal")),
                    parsers.num(m.get("demReatP")),
                    parsers.num(m.get("demReatFP")),
                    parsers.num(m.get("demAtivP")),
                    parsers.num(m.get("demAtivFP")),
                    parsers.num(m.get("demUltrapaP")),
                    parsers.num(m.get("demUltrapaFP")),
                    parsers.num(m.get("ativaFP_TU")),
                    parsers.num(m.get("ativaFP_TE")),
                    parsers.num(m.get("ativaP_TU")),
                    parsers.num(m.get("ativaP_TE")),
                    parsers.num(m.get("reatPorcent")),
                    parsers.num(m.get("totalMontante")),
                    parsers.data_iso(m.get("dataVencimento")),
                    parsers.data_iso(m.get("dataPagamento")),
                )
            )
        con.executemany(
            """
            INSERT OR REPLACE INTO consumo_a_mensal (
                codigo_uc, ano, mes, num_doc_calculo, data_calculo, dia_fat,
                data_inicio_faixa, data_fim_faixa,
                consumo_ativa_p, consumo_ativa_fp, consumo_ativa_int, consumo_ativa_res,
                consumo_reativa_p, consumo_reativa_fp, consumo_reativa_res,
                demanda_medida_p, demanda_medida_fp, demanda_contratada_p, demanda_contratada_fp,
                reativo_p, reativo_fp, reativo_total, dem_reat_p, dem_reat_fp,
                dem_ativ_p, dem_ativ_fp, dem_ultrap_p, dem_ultrap_fp,
                ativa_fp_tu, ativa_fp_te, ativa_p_tu, ativa_p_te, reat_porcent,
                total_montante, data_vencimento, data_pagamento
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            linhas,
        )
        n += len(linhas)
    logger.info("Consumo A: %s meses (ponta/FP fundidos).", n)
    return n


# ---------------------------------------------------------------------------
# Orquestracao
# ---------------------------------------------------------------------------


def processar(
    entrada: Path | str = _DEFAULT_ENTRADA,
    banco: Path | str = _DEFAULT_BANCO,
    *,
    rebuild: bool = True,
    entrada_pdf: Path | str | None = _DEFAULT_ENTRADA_PDF,
) -> dict[str, Any]:
    entrada_path = Path(entrada)
    entrada_pdf_path = Path(entrada_pdf) if entrada_pdf else None
    banco_path = Path(banco)
    inicio = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    con = db.conectar(banco_path)
    try:
        if rebuild:
            db.reconstruir(con)
        else:
            db.aplicar_schema(con)
        con.commit()

        n_col, n_uc = carregar_listagem(con, entrada_path)
        n_cad = carregar_cadastros(con, entrada_path)
        n_fat = carregar_faturas(con, entrada_path)
        n_b = carregar_consumo_b(con, entrada_path)
        n_a = carregar_consumo_a(con, entrada_path)
        n_suspeita = qualidade_demanda.atualizar_demanda_suspeita(con)
        atualizar_classe_tarifaria(con)

        # Modulo 1B: o PDF entra depois da listagem, porque a ligacao com a UC
        # usa uc.instalacao. A conciliacao exige as duas origens ja carregadas.
        resumo_pdf = {"instalacoes": 0, "meses": 0, "faturas": 0, "sem_uc": 0}
        resumo_conc: dict[str, int] = {}
        if entrada_pdf_path:
            resumo_pdf = pdf_loader.carregar_consumo_pdf(con, entrada_pdf_path)
            resumo_conc = conciliacao.conciliar(con)
        fim = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        con.execute(
            """
            INSERT INTO carga_execucao (
                iniciado_em, concluido_em, n_coletiva, n_uc, n_cadastro,
                n_fatura, n_consumo_b, n_consumo_a, pasta_entrada
            ) VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (inicio, fim, n_col, n_uc, n_cad, n_fat, n_b, n_a, str(entrada_path.resolve())),
        )
        con.execute("ANALYZE")
        con.commit()
    finally:
        con.close()

    resumo = {
        "banco": str(banco_path.resolve()),
        "entrada": str(entrada_path.resolve()),
        "n_coletiva": n_col,
        "n_uc": n_uc,
        "n_cadastro": n_cad,
        "n_fatura": n_fat,
        "n_consumo_b": n_b,
        "n_consumo_a": n_a,
        "n_demanda_suspeita": n_suspeita,
        "n_pdf_instalacoes": resumo_pdf["instalacoes"],
        "n_pdf_meses": resumo_pdf["meses"],
        "n_pdf_faturas": resumo_pdf["faturas"],
        "n_pdf_sem_uc": resumo_pdf["sem_uc"],
        "n_divergencias_criticas": resumo_conc.get("critica", 0),
        "n_divergencias_alerta": resumo_conc.get("alerta", 0),
    }
    logger.info("Banco em %s", resumo["banco"])
    return resumo


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    parser = argparse.ArgumentParser(
        description="Modulo 2 — trata JSON do Modulo 1 e grava SQLite."
    )
    parser.add_argument("--entrada", type=Path, default=_DEFAULT_ENTRADA)
    parser.add_argument(
        "--entrada-pdf",
        type=Path,
        default=_DEFAULT_ENTRADA_PDF,
        help="JSON de faturas do Modulo 1B.",
    )
    parser.add_argument(
        "--sem-pdf",
        action="store_true",
        help="Ignora o Modulo 1B (nao carrega PDF nem concilia).",
    )
    parser.add_argument("--banco", type=Path, default=_DEFAULT_BANCO)
    parser.add_argument(
        "--append",
        action="store_true",
        help="Nao recria o banco; faz UPSERT em cima do arquivo existente.",
    )
    args = parser.parse_args()
    if not args.entrada.exists():
        print(f"Pasta de entrada nao encontrada: {args.entrada}", file=sys.stderr)
        return 1
    resumo = processar(
        args.entrada,
        args.banco,
        rebuild=not args.append,
        entrada_pdf=None if args.sem_pdf else args.entrada_pdf,
    )
    print()
    print("Carga concluida.")
    for chave, valor in resumo.items():
        print(f"  {chave}: {valor}")
    print()
    print("Visoes para o Modulo 3: v_uc, v_consumo_mensal, v_consumo_a_efetivo, v_fatura")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
