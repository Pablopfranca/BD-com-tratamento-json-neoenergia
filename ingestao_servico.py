"""Jobs de ingestão (Módulo 1 API e Módulo 1B PDF) disparados pela API web."""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import sys
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

from . import conciliacao, db, pdf_loader
from .tratamento import _DEFAULT_ENTRADA, _DEFAULT_BANCO, processar
from .uc_nome import numeros_exibicao

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parent.parent
_MODULO1B_ROOT = _REPO_ROOT / "modulo1b"
_INBOX_PDF = _MODULO1B_ROOT / "data" / "inbox"
_STAGING_PDF = _MODULO1B_ROOT / "data" / "staging_pdf"
MODOS_APLICACAO_PDF = ("ignorar", "preencher", "substituir")
MODO_APLICACAO_PADRAO_PDF = "substituir"
_BANCO = Path(_DEFAULT_BANCO)
_MODULO2_DIR = Path(__file__).resolve().parent
_HISTORICO_FILE = _MODULO2_DIR / "data" / "ingestao_historico.json"
_MAX_HISTORICO = 80

_lock = threading.Lock()
_jobs: dict[str, "JobIngestao"] = {}
_ultimo_diagnostico_pdf: dict[str, Any] = {}


class StatusJob(str, Enum):
    pendente = "pendente"
    executando = "executando"
    aguardando_decisao = "aguardando_decisao"
    concluido = "concluido"
    erro = "erro"


ModoApi = Literal["listagem", "completo", "selecionado"]


@dataclass
class SelecaoIngestaoApi:
    codigos_uc: list[str] = field(default_factory=list)
    conta_coletiva: str | None = None
    limite: int | None = None
    somente_sem_detalhe: bool = False
    atualizar_listagem: bool = True


@dataclass
class JobIngestao:
    id: str
    tipo: Literal["pdf", "api"]
    status: StatusJob = StatusJob.pendente
    etapa: str = ""
    criado_em: str = ""
    atualizado_em: str = ""
    resultado: dict[str, Any] = field(default_factory=dict)
    erro: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tipo": self.tipo,
            "status": self.status.value,
            "etapa": self.etapa,
            "criado_em": self.criado_em,
            "atualizado_em": self.atualizado_em,
            "resultado": self.resultado,
            "erro": self.erro,
        }


def _agora() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def obter_job(job_id: str) -> JobIngestao | None:
    with _lock:
        return _jobs.get(job_id)


def ultimo_job() -> JobIngestao | None:
    with _lock:
        if not _jobs:
            return None
        return max(_jobs.values(), key=lambda j: j.criado_em)


def job_em_andamento() -> JobIngestao | None:
    """Job em execução ou aguardando decisão do relatório (para restaurar a tela)."""
    with _lock:
        for job in _jobs.values():
            if job.status in (
                StatusJob.pendente,
                StatusJob.executando,
                StatusJob.aguardando_decisao,
            ):
                return job
    return None


def pdf_aguardando_decisao() -> JobIngestao | None:
    with _lock:
        for job in _jobs.values():
            if job.tipo == "pdf" and job.status == StatusJob.aguardando_decisao:
                return job
    return None


def _resumo_job(job: JobIngestao) -> dict[str, Any]:
    resultado = job.resultado or {}
    if job.tipo == "pdf":
        arquivos = resultado.get("arquivos") or []
        linhas = []
        for item in arquivos:
            if not isinstance(item, dict):
                continue
            linhas.append(
                {
                    "nome": item.get("arquivo"),
                    "sucesso": bool(item.get("sucesso")),
                    "faturas_extraidas": item.get("faturas_extraidas"),
                    "instalacoes": item.get("instalacoes"),
                    "erro": item.get("erro"),
                }
            )
        return {
            "titulo": f"PDF — {len(linhas)} arquivo(s)",
            "n_ok": sum(1 for a in linhas if a["sucesso"]),
            "n_falha": sum(1 for a in linhas if not a["sucesso"]),
            "arquivos": linhas,
        }
    modo = resultado.get("modo") or "api"
    ing = resultado.get("ingestao") or {}
    listagem = resultado.get("listagem") or {}
    sel = resultado.get("selecao") or {}
    if modo == "listagem":
        titulo = "API — listagem de UCs"
        extra = listagem
    elif modo == "selecionado":
        n = ing.get("ucs_selecionadas") or sel.get("n_codigos_informados") or "?"
        titulo = f"API — detalhe de {n} UC(s)"
        extra = {"selecao": sel, "ingestao": ing}
    else:
        titulo = "API — ingestão completa"
        extra = ing
    return {
        "titulo": titulo,
        "modo": modo,
        "detalhes": extra,
    }


def _gravar_historico(job: JobIngestao) -> None:
    entrada = {
        **job.to_dict(),
        "resumo": _resumo_job(job),
    }
    _HISTORICO_FILE.parent.mkdir(parents=True, exist_ok=True)
    historico: list[dict[str, Any]] = []
    if _HISTORICO_FILE.is_file():
        try:
            bruto = json.loads(_HISTORICO_FILE.read_text(encoding="utf-8"))
            if isinstance(bruto, list):
                historico = bruto
        except (json.JSONDecodeError, OSError):
            historico = []
    historico = [h for h in historico if h.get("id") != job.id]
    historico.insert(0, entrada)
    historico = historico[:_MAX_HISTORICO]
    _HISTORICO_FILE.write_text(
        json.dumps(historico, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def listar_historico_jobs(limite: int = 40) -> list[dict[str, Any]]:
    historico: list[dict[str, Any]] = []
    if _HISTORICO_FILE.is_file():
        try:
            bruto = json.loads(_HISTORICO_FILE.read_text(encoding="utf-8"))
            if isinstance(bruto, list):
                historico = bruto
        except (json.JSONDecodeError, OSError):
            historico = []
    vistos = {h.get("id") for h in historico}
    with _lock:
        for job in sorted(_jobs.values(), key=lambda j: j.criado_em, reverse=True):
            if job.id in vistos:
                continue
            if job.status in (StatusJob.concluido, StatusJob.erro):
                historico.insert(
                    0,
                    {**job.to_dict(), "resumo": _resumo_job(job)},
                )
    saida = []
    for item in historico[:limite]:
        resumo = item.get("resumo") or _resumo_job(
            JobIngestao(
                id=item.get("id", ""),
                tipo=item.get("tipo", "pdf"),
                status=StatusJob(item.get("status", "concluido")),
                resultado=item.get("resultado") or {},
                erro=item.get("erro"),
            )
        )
        saida.append(
            {
                "id": item.get("id"),
                "tipo": item.get("tipo"),
                "status": item.get("status"),
                "etapa": item.get("etapa"),
                "criado_em": item.get("criado_em"),
                "atualizado_em": item.get("atualizado_em"),
                "erro": item.get("erro"),
                "resumo": resumo,
            }
        )
    return saida


def _atualizar(job: JobIngestao, **kwargs: Any) -> None:
    with _lock:
        for chave, valor in kwargs.items():
            setattr(job, chave, valor)
        job.atualizado_em = _agora()
        novo_status = kwargs.get("status")
        if novo_status in (StatusJob.concluido, StatusJob.erro):
            _gravar_historico(job)


def _criar_job(tipo: Literal["pdf", "api"]) -> JobIngestao:
    job = JobIngestao(
        id=uuid.uuid4().hex[:12],
        tipo=tipo,
        criado_em=_agora(),
        atualizado_em=_agora(),
    )
    with _lock:
        _jobs[job.id] = job
    return job


def _import_modulo1b() -> SimpleNamespace:
    if str(_MODULO1B_ROOT) not in sys.path:
        sys.path.insert(0, str(_MODULO1B_ROOT))
    from models import json_store
    from services import aplicacao_json, registro_pdf

    return SimpleNamespace(
        json_store=json_store,
        aplicacao=aplicacao_json,
        registro=registro_pdf,
    )


def _sincronizar_pdf_no_banco() -> dict[str, Any]:
    if not _BANCO.is_file():
        raise FileNotFoundError(
            "Banco SQLite inexistente. Rode primeiro a ingestão da API (listagem) "
            "ou o tratamento manual."
        )
    con = db.conectar(_BANCO)
    try:
        db.aplicar_schema(con)
        resumo_pdf = pdf_loader.carregar_consumo_pdf(con, pdf_loader.DEFAULT_ENTRADA_PDF)
        resumo_conc = conciliacao.conciliar(con)
        con.commit()
    finally:
        con.close()
    return {**resumo_pdf, **resumo_conc}


def _tratamento_api(rebuild: bool) -> dict[str, Any]:
    return processar(
        _DEFAULT_ENTRADA,
        _BANCO,
        rebuild=rebuild,
        entrada_pdf=pdf_loader.DEFAULT_ENTRADA_PDF,
    )


def _pasta_staging_pdf(job_id: str) -> Path:
    return _STAGING_PDF / job_id


def _enriquecer_relatorio_uc(relatorio: dict[str, Any]) -> None:
    """Acrescenta o número da UC (principal) a cada detalhe, pela instalação cadastrada.

    A instalação fica só como auxiliar. Sem cadastro no banco, ``numero_uc`` fica vazio.
    """
    detalhes = relatorio.get("detalhes") or []
    instalacoes = sorted({d.get("instalacao") for d in detalhes if d.get("instalacao")})
    mapa: dict[str, str] = {}
    if instalacoes and _BANCO.is_file():
        con = db.conectar(_BANCO)
        try:
            marcadores = ",".join("?" * len(instalacoes))
            linhas = con.execute(
                f"""
                SELECT codigo_uc, codigo_uc_aneel, instalacao
                FROM uc
                WHERE instalacao IN ({marcadores})
                ORDER BY codigo_uc
                """,
                instalacoes,
            ).fetchall()
        finally:
            con.close()
        for r in linhas:
            principal, _ = numeros_exibicao(
                r["codigo_uc"],
                codigo_uc_aneel=r["codigo_uc_aneel"],
                instalacao=r["instalacao"],
            )
            mapa.setdefault(r["instalacao"], principal)
    for d in detalhes:
        d["numero_uc"] = mapa.get(d.get("instalacao"))


def _aplicar_pdf_no_store(
    job: JobIngestao,
    modo: str,
    staging: Path,
    por_arquivo: list[dict[str, Any]],
    extracao: list[dict[str, Any]],
    registro_pendente: dict[str, Any],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Grava o staging no store JSON, marca os PDFs no registro e sincroniza o banco."""
    m = _import_modulo1b()
    _atualizar(job, etapa=f"Gravando JSON (modo: {modo})")
    aplicacao = m.aplicacao.aplicar_pastas(staging, m.json_store.DEFAULT_JSON_DIR, modo)

    registro = m.registro.carregar_registro(m.registro.DEFAULT_REGISTRO)
    registro.update(registro_pendente)
    m.registro.salvar_registro(registro, m.registro.DEFAULT_REGISTRO)

    _atualizar(job, etapa="Atualizando banco (PDF)")
    sync = _sincronizar_pdf_no_banco()
    shutil.rmtree(staging, ignore_errors=True)

    resultado = {
        "modo_aplicado": modo,
        "arquivos": por_arquivo,
        "extracao": extracao,
        "aplicacao": aplicacao,
        "banco": sync,
        **(extra or {}),
    }
    _atualizar(
        job,
        status=StatusJob.concluido,
        etapa="Concluído",
        resultado=resultado,
    )
    _registrar_diagnostico_pdf(job.id, resultado)
    return resultado


def _executar_pdf_job(
    job: JobIngestao,
    arquivos: list[tuple[str, bytes]],
    gerar_relatorio: bool = False,
    reprocessar: bool = False,
) -> None:
    """``arquivos``: pares (nome, conteúdo) dos PDFs enviados.

    Extrai para uma pasta de staging (o store não é tocado ainda). Se
    ``gerar_relatorio`` for verdadeiro, para em ``aguardando_decisao`` com o
    relatório de diferenças; caso contrário aplica o modo padrão direto.
    """
    _atualizar(job, status=StatusJob.executando, etapa="Salvando PDFs")
    por_arquivo: list[dict[str, Any]] = []
    extracao: list[dict[str, Any]] = []
    registro_pendente: dict[str, Any] = {}

    try:
        m = _import_modulo1b()
        _INBOX_PDF.mkdir(parents=True, exist_ok=True)
        staging = _pasta_staging_pdf(job.id)
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        registro = m.registro.carregar_registro(m.registro.DEFAULT_REGISTRO)

        for nome, conteudo in arquivos:
            if not conteudo:
                continue
            nome_limpo = Path(nome).name
            digest = m.registro.sha256_bytes(conteudo)

            if digest in registro_pendente:
                por_arquivo.append(
                    {
                        "arquivo": nome,
                        "sucesso": True,
                        "ignorado": True,
                        "faturas_extraidas": 0,
                        "motivo": "mesmo PDF enviado mais de uma vez neste lote",
                    }
                )
                continue

            ja_ingerido = registro.get(digest)
            if ja_ingerido and not reprocessar:
                por_arquivo.append(
                    {
                        "arquivo": nome,
                        "sucesso": True,
                        "ignorado": True,
                        "faturas_extraidas": 0,
                        "motivo": (
                            "já ingerido em "
                            f"{ja_ingerido.get('data_ingestao', '?')}"
                        ),
                    }
                )
                continue

            destino = _INBOX_PDF / nome_limpo
            destino.write_bytes(conteudo)
            _atualizar(job, etapa=f"Extraindo {nome_limpo}")
            try:
                resumo = m.json_store.extrair_e_salvar_json(
                    destino, pasta=staging, modo="merge"
                )
                extracao.append(resumo)
                faturas = int(resumo.get("faturas_extraidas", 0) or 0)
                m.registro.registrar(registro_pendente, digest, nome_limpo, faturas)
                por_arquivo.append(
                    {
                        "arquivo": nome,
                        "sucesso": True,
                        "faturas_extraidas": faturas,
                        "instalacoes": resumo.get("instalacoes", 0),
                        "competencias_no_json": resumo.get("competencias_no_disco", 0),
                    }
                )
            except Exception as exc:
                logger.exception("Falha ao extrair %s", nome)
                por_arquivo.append(
                    {
                        "arquivo": nome,
                        "sucesso": False,
                        "erro": str(exc),
                    }
                )

        if not por_arquivo:
            raise ValueError("Nenhum arquivo PDF válido foi enviado.")

        n_extraidos = len(registro_pendente)
        n_ignorados = sum(1 for a in por_arquivo if a.get("ignorado"))
        n_erros = sum(1 for a in por_arquivo if not a.get("sucesso"))
        if n_extraidos == 0 and n_ignorados == 0:
            raise ValueError("Nenhum arquivo PDF pôde ser extraído.")

        if n_extraidos == 0:
            shutil.rmtree(staging, ignore_errors=True)
            _atualizar(
                job,
                status=StatusJob.concluido,
                etapa="Concluído (nada novo para ingerir)",
                resultado={
                    "arquivos": por_arquivo,
                    "modo_aplicado": None,
                    "mensagem": "Todos os PDFs já foram ingeridos; nenhuma alteração feita.",
                },
            )
            return

        if gerar_relatorio:
            _atualizar(job, etapa="Comparando com o histórico")
            relatorio = m.aplicacao.comparar_pastas(staging, m.json_store.DEFAULT_JSON_DIR)
            _enriquecer_relatorio_uc(relatorio)
            # Competências novas, idênticas e preenchíveis (campo vazio a preencher)
            # entram direto. Só existe decisão quando há valor já existente que mudaria.
            precisa_decisao = relatorio["faturas_divergentes"] > 0
            if not precisa_decisao:
                _aplicar_pdf_no_store(
                    job,
                    MODO_APLICACAO_PADRAO_PDF,
                    staging,
                    por_arquivo,
                    extracao,
                    registro_pendente,
                    extra={"relatorio": relatorio, "aplicado_automaticamente": True},
                )
                return
            _atualizar(
                job,
                status=StatusJob.aguardando_decisao,
                etapa="Aguardando sua decisão sobre o relatório",
                resultado={
                    "arquivos": por_arquivo,
                    "extracao": extracao,
                    "relatorio": relatorio,
                    "registro_pendente": registro_pendente,
                    "erros_extracao": n_erros,
                },
            )
            return

        _aplicar_pdf_no_store(
            job,
            MODO_APLICACAO_PADRAO_PDF,
            staging,
            por_arquivo,
            extracao,
            registro_pendente,
        )
    except Exception as exc:
        logger.exception("Falha na ingestão PDF")
        _atualizar(
            job,
            status=StatusJob.erro,
            etapa="Erro",
            erro=str(exc),
            resultado={"arquivos": por_arquivo},
        )
        with _lock:
            _ultimo_diagnostico_pdf["ultimo_erro"] = str(exc)
            _ultimo_diagnostico_pdf["arquivos"] = por_arquivo
            _ultimo_diagnostico_pdf["job_id"] = job.id


def _continuar_pdf_job(job: JobIngestao, modo: str) -> None:
    previo = dict(job.resultado or {})
    try:
        _aplicar_pdf_no_store(
            job,
            modo,
            _pasta_staging_pdf(job.id),
            previo.get("arquivos") or [],
            previo.get("extracao") or [],
            previo.get("registro_pendente") or {},
        )
    except Exception as exc:
        logger.exception("Falha ao aplicar relatório PDF")
        _atualizar(
            job,
            status=StatusJob.erro,
            etapa="Erro",
            erro=str(exc),
            resultado={**previo, "modo_solicitado": modo},
        )


def aplicar_pdf_job(job_id: str, modo: str) -> JobIngestao:
    """Aplica o modo escolhido a um job que está aguardando decisão."""
    if modo not in MODOS_APLICACAO_PDF:
        raise ValueError(f"Modo inválido. Use um de: {', '.join(MODOS_APLICACAO_PDF)}.")
    job = obter_job(job_id)
    if job is None:
        raise KeyError(job_id)
    with _lock:
        if job.tipo != "pdf" or job.status != StatusJob.aguardando_decisao:
            raise ValueError("Este job não está aguardando decisão.")
        job.status = StatusJob.executando
        job.etapa = "Aplicando"
        job.atualizado_em = _agora()

    def _runner() -> None:
        _continuar_pdf_job(job, modo)

    threading.Thread(target=_runner, daemon=True).start()
    return job


def cancelar_pdf_job(job_id: str) -> JobIngestao:
    """Descarta o relatório pendente: nada é gravado e os PDFs não entram no registro."""
    job = obter_job(job_id)
    if job is None:
        raise KeyError(job_id)
    with _lock:
        if job.tipo != "pdf" or job.status != StatusJob.aguardando_decisao:
            raise ValueError("Este job não está aguardando decisão.")
    shutil.rmtree(_pasta_staging_pdf(job_id), ignore_errors=True)
    previo = dict(job.resultado or {})
    _atualizar(
        job,
        status=StatusJob.concluido,
        etapa="Cancelado pelo usuário",
        resultado={
            "arquivos": previo.get("arquivos") or [],
            "modo_aplicado": None,
            "cancelado": True,
            "mensagem": "Relatório descartado; nenhuma alteração feita.",
        },
    )
    return job


def _codigos_sem_detalhe_api() -> set[str]:
    if not _BANCO.is_file():
        return set()
    con = db.conectar(_BANCO)
    try:
        rows = con.execute(
            """
            SELECT u.codigo_uc
            FROM uc u
            WHERE NOT EXISTS (
                SELECT 1 FROM consumo_a_mensal a WHERE a.codigo_uc = u.codigo_uc
            )
            AND NOT EXISTS (
                SELECT 1 FROM consumo_b b WHERE b.codigo_uc = u.codigo_uc
            )
            AND NOT EXISTS (
                SELECT 1 FROM uc_cadastro c WHERE c.codigo_uc = u.codigo_uc
            )
            """
        ).fetchall()
        return {r["codigo_uc"] for r in rows}
    finally:
        con.close()


def _executar_api_job(
    job: JobIngestao,
    usuario: str,
    senha: str,
    modo: ModoApi,
    selecao: SelecaoIngestaoApi | None = None,
) -> None:
    _atualizar(job, status=StatusJob.executando, etapa="Autenticando no portal")

    try:
        from modulo1.neoenergia_ingestor import NeoenergiaIngestionError, NeoenergiaIngestor

        ingestor = NeoenergiaIngestor(username=usuario.strip(), password=senha)
        if modo == "listagem":
            listagem = ingestor.coletar_unidades()
            _atualizar(job, etapa="Gravando listagem no SQLite")
            rebuild = not _BANCO.is_file()
            resumo = _tratamento_api(rebuild=rebuild)
            _atualizar(
                job,
                status=StatusJob.concluido,
                etapa="Concluído",
                resultado={
                    "modo": modo,
                    "listagem": listagem.resumo(),
                    "tratamento": resumo,
                },
            )
            return

        if modo == "selecionado":
            sel = selecao or SelecaoIngestaoApi()
            permitir = _codigos_sem_detalhe_api() if sel.somente_sem_detalhe else None
            if sel.atualizar_listagem:
                _atualizar(job, etapa="Atualizando listagem (~2 min)")
            else:
                _atualizar(job, etapa="Reutilizando listagem em disco")
            _atualizar(job, etapa="Coletando histórico das UCs selecionadas")
            summary = ingestor.run_detalhamento_personalizado(
                codigos_uc=sel.codigos_uc or None,
                conta_coletiva=sel.conta_coletiva,
                limite=sel.limite,
                atualizar_listagem=sel.atualizar_listagem,
                permitir_codigos=permitir,
            )
            _atualizar(job, etapa="Atualizando SQLite")
            resumo = _tratamento_api(rebuild=not _BANCO.is_file())
            _atualizar(
                job,
                status=StatusJob.concluido,
                etapa="Concluído",
                resultado={
                    "modo": modo,
                    "selecao": {
                        "conta_coletiva": sel.conta_coletiva,
                        "limite": sel.limite,
                        "somente_sem_detalhe": sel.somente_sem_detalhe,
                        "atualizar_listagem": sel.atualizar_listagem,
                        "n_codigos_informados": len(sel.codigos_uc),
                    },
                    "ingestao": summary,
                    "tratamento": resumo,
                },
            )
            return

        _atualizar(job, etapa="Coletando listagem e histórico (pode levar horas)")
        summary = ingestor.run_full_ingestion()
        _atualizar(job, etapa="Atualizando SQLite")
        rebuild = not _BANCO.is_file()
        resumo = _tratamento_api(rebuild=rebuild)
        _atualizar(
            job,
            status=StatusJob.concluido,
            etapa="Concluído",
            resultado={"modo": modo, "ingestao": summary, "tratamento": resumo},
        )
    except NeoenergiaIngestionError as exc:
        _atualizar(job, status=StatusJob.erro, etapa="Erro", erro=str(exc))
    except Exception as exc:
        logger.exception("Falha na ingestão API")
        _atualizar(job, status=StatusJob.erro, etapa="Erro", erro=str(exc))


def iniciar_pdf_em_thread(
    arquivos: list[tuple[str, bytes]],
    gerar_relatorio: bool = False,
    reprocessar: bool = False,
) -> str:
    with _lock:
        ocupado = any(
            j.tipo == "pdf"
            and j.status
            in (StatusJob.pendente, StatusJob.executando, StatusJob.aguardando_decisao)
            for j in _jobs.values()
        )
    if ocupado:
        raise ValueError(
            "Já existe uma ingestão de PDF em andamento ou aguardando decisão. "
            "Aguarde terminar (ou aplique/cancele o relatório) antes de enviar outros PDFs."
        )
    job = _criar_job("pdf")

    def _runner() -> None:
        _executar_pdf_job(job, arquivos, gerar_relatorio, reprocessar)

    threading.Thread(target=_runner, daemon=True).start()
    return job.id


def _registrar_diagnostico_pdf(job_id: str, resultado: dict[str, Any]) -> None:
    with _lock:
        _ultimo_diagnostico_pdf.clear()
        _ultimo_diagnostico_pdf.update(
            {
                "job_id": job_id,
                "atualizado_em": _agora(),
                "arquivos": resultado.get("arquivos", []),
                "banco": resultado.get("banco", {}),
                "extracao": resultado.get("extracao", []),
            }
        )


def diagnostico_pdf() -> dict[str, Any]:
    """Estado do pipeline PDF (disco, banco e último job)."""
    from . import pdf_loader

    pasta_json = pdf_loader.DEFAULT_ENTRADA_PDF
    n_json = len(list(pasta_json.glob("*.json"))) if pasta_json.is_dir() else 0
    inbox: list[str] = []
    if _INBOX_PDF.is_dir():
        inbox = sorted(p.name for p in _INBOX_PDF.glob("*.pdf"))

    banco: dict[str, Any] = {}
    if _BANCO.is_file():
        con = db.conectar(_BANCO)
        try:
            row = con.execute(
                """
                SELECT
                    COUNT(DISTINCT codigo_uc) AS ucs,
                    COUNT(*) AS meses
                FROM consumo_pdf_mensal
                """
            ).fetchone()
            if row is not None:
                banco["ucs_com_pdf"] = row["ucs"] or 0
                banco["meses_pdf"] = row["meses"] or 0
            resumo = con.execute(
                "SELECT COUNT(*) AS n FROM consumo_pdf_resumo"
            ).fetchone()
            banco["instalacoes_resumo"] = resumo["n"] if resumo else 0
        except sqlite3.OperationalError:
            banco["ucs_com_pdf"] = 0
            banco["meses_pdf"] = 0
        finally:
            con.close()

    with _lock:
        ultimo = dict(_ultimo_diagnostico_pdf)
    job = ultimo_job()
    job_pdf = (
        job.to_dict()
        if job is not None and job.tipo == "pdf"
        else None
    )

    return {
        "pasta_json": str(pasta_json),
        "arquivos_json": n_json,
        "inbox_pdf": inbox,
        "banco": banco,
        "ultima_carga": ultimo,
        "ultimo_job_pdf": job_pdf,
    }


def iniciar_api_em_thread(
    usuario: str,
    senha: str,
    modo: ModoApi,
    selecao: SelecaoIngestaoApi | None = None,
) -> str:
    job = _criar_job("api")

    def _runner() -> None:
        _executar_api_job(job, usuario, senha, modo, selecao)

    threading.Thread(target=_runner, daemon=True).start()
    return job.id
