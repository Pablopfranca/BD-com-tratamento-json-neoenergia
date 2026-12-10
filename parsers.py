"""Conversoes de tipos a partir dos JSON da Neoenergia."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable, Mapping


def atomo(valor: Any) -> str | None:
    if valor is None or valor == "":
        return None
    if isinstance(valor, (dict, list)):
        import json

        return json.dumps(valor, ensure_ascii=False)
    return str(valor).strip() or None


def texto(valor: Any) -> str | None:
    if valor is None or valor == "":
        return None
    if isinstance(valor, (dict, list)):
        return None
    saida = str(valor).strip()
    return saida or None


def codigo_descricao(valor: Any) -> tuple[str | None, str | None]:
    if valor is None or valor == "":
        return None, None
    if isinstance(valor, Mapping):
        codigo = texto(valor.get("codigo"))
        descricao = texto(valor.get("descricao"))
        return codigo, descricao
    t = texto(valor)
    return t, t


def rotulo(valor: Any) -> str | None:
    """Codigo/descricao aninhados viram texto (ex.: tipoFatura)."""
    codigo, descricao = codigo_descricao(valor)
    return descricao or codigo


def classe_tarifaria(
    grupo: str | None,
    optante: int,
    sub_grupo: str | None = None,
) -> str:
    """
    A = Grupo A real.
    B = Grupo B comum.
    B_OPTANTE = familia B, historico muitas vezes via endpoint de Grupo A (sem demanda).
    Subgrupo do JSON de consumo (A4, B3...) prevalece sobre a flag da listagem.
    """
    sub = (sub_grupo or "").strip().upper()
    g = (grupo or "").strip().upper()
    if sub.startswith("A"):
        return "A"
    if g == "A":
        return "A"
    if optante:
        return "B_OPTANTE"
    return "B"


def flag_x(valor: Any) -> int:
    if valor is None or valor is False:
        return 0
    if valor is True:
        return 1
    texto = str(valor).strip().upper()
    return 1 if texto in {"X", "S", "SIM", "TRUE", "1"} else 0


def num(valor: Any) -> float | None:
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    texto = str(valor).strip()
    if not texto or texto.lower() in {"null", "none"}:
        return None
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    try:
        return float(texto)
    except ValueError:
        return None


def inteiro(valor: Any) -> int | None:
    n = num(valor)
    if n is None:
        return None
    return int(n)


def data_iso(valor: Any) -> str | None:
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto or set(texto) <= {"0", "-", "/"}:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d", "%Y%m%d"):
        try:
            return datetime.strptime(texto, fmt).date().isoformat()
        except ValueError:
            continue
    if len(texto) == 7 and texto[4] == "/":  # 2026/07
        try:
            return datetime.strptime(texto + "/01", "%Y/%m/%d").date().isoformat()[:7]
        except ValueError:
            return None
    return None


def ano_mes_de_referencia(valor: Any) -> tuple[int | None, int | None]:
    texto = str(valor or "").strip()
    if "/" in texto:
        a, _, b = texto.partition("/")
        # 07/2026 ou 2026/07
        if len(b) == 4 and b.isdigit():
            return inteiro(b), inteiro(a)
        if len(a) == 4 and a.isdigit():
            return inteiro(a), inteiro(b)
    return None, None


def dias_inclusive(inicio: str | None, fim: str | None) -> int | None:
    if not inicio or not fim:
        return None
    try:
        return (date.fromisoformat(fim) - date.fromisoformat(inicio)).days + 1
    except ValueError:
        return None


def _doc_numero(bloco: Any) -> tuple[str | None, str | None]:
    if not isinstance(bloco, Mapping):
        return None, None
    tipo = bloco.get("tipo")
    tipo_cod = None
    if isinstance(tipo, Mapping):
        tipo_cod = tipo.get("codigo")
    elif tipo:
        tipo_cod = str(tipo)
    numero = bloco.get("numero")
    return (str(numero) if numero else None), (str(tipo_cod) if tipo_cod else None)


def _fone(bloco: Any) -> str | None:
    if not isinstance(bloco, Mapping):
        return None
    ddd = bloco.get("ddd")
    numero = bloco.get("numero")
    partes = [str(p).strip() for p in (ddd, numero) if p]
    return " ".join(partes) or None


def cliente_campos(cliente: Any) -> dict[str, Any]:
    if not isinstance(cliente, Mapping):
        return {}
    doc, tipo = _doc_numero(cliente.get("documento"))
    doc2, tipo2 = _doc_numero(cliente.get("segundoDocumento"))
    doc2_bloco = cliente.get("segundoDocumento") if isinstance(cliente.get("segundoDocumento"), Mapping) else {}
    contato = cliente.get("contato") if isinstance(cliente.get("contato"), Mapping) else {}
    celular = _fone(contato.get("celular"))
    telefone = _fone(contato.get("telefone"))
    return {
        "cliente_codigo": cliente.get("codigo"),
        "cliente_nome": cliente.get("nome"),
        "cliente_documento": doc,
        "cliente_documento_tipo": tipo,
        "cliente_email": contato.get("email"),
        "cliente_telefone": celular or telefone,
        "cliente_atualizacao": data_iso(cliente.get("dataAtualizacao"))
        or texto(cliente.get("dataAtualizacao")),
        "cliente_nascimento": data_iso(cliente.get("dataNascimento")),
        "cliente_doc2": doc2,
        "cliente_doc2_tipo": tipo2,
        "cliente_doc2_uf": texto(doc2_bloco.get("uf")),
    }


def endereco_listagem(bloco: Any, prefixo: str) -> dict[str, Any]:
    if not isinstance(bloco, Mapping):
        bloco = {}
    return {
        f"{prefixo}logradouro": bloco.get("endereco"),
        f"{prefixo}bairro": bloco.get("bairro"),
        f"{prefixo}municipio": bloco.get("municipio"),
        f"{prefixo}cep": bloco.get("cep"),
        f"{prefixo}uf": bloco.get("uf"),
    }


def fundir_faixas(linhas: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """
    O historico Grupo A devolve 2 registros por mes: um com valores de ponta
    e outro com fora-ponta. Junta pelo maximo numerico (o outro lado vem 0).
    """
    acc: dict[str, Any] = {}
    for linha in linhas:
        for chave, valor in linha.items():
            if valor in (None, ""):
                continue
            n = num(valor)
            if n is not None:
                atual = acc.get(chave)
                if atual is None or n > (num(atual) or float("-inf")):
                    acc[chave] = valor
            elif chave not in acc:
                acc[chave] = valor
    return acc
