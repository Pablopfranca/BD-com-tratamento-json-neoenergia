"""Nome de exibição da UC e códigos mostrados na interface."""

from __future__ import annotations

import re
from typing import Any


def _texto(valor: Any) -> str:
    return str(valor or "").strip()


def _sem_zeros_esquerda(valor: str) -> str:
    if valor.isdigit():
        return valor.lstrip("0") or "0"
    return valor


def _digitos_uc(valor: Any) -> str:
    return re.sub(r"\D", "", _texto(valor))


def parece_numero_uc_aneel(valor: Any) -> bool:
    """Número da UC na fatura / cadastro ANEEL (11 ou 12 dígitos)."""
    digs = _digitos_uc(valor)
    return len(digs) >= 11


def nome_local_invalido(valor: Any) -> bool:
    """Rejeita chave de NF-e ou sequências longas só com dígitos (erro de extração)."""
    t = _texto(valor)
    if not t:
        return False
    digs = _digitos_uc(t)
    if len(digs) >= 40:
        return True
    compacto = re.sub(r"\s+", "", t)
    if len(digs) >= 20 and len(digs) >= len(compacto) * 0.75:
        return True
    if re.fullmatch(r"[\d\s]{20,}", t):
        return True
    return False


def sanitizar_nome_local(valor: Any) -> str | None:
    t = _texto(valor)
    if not t or nome_local_invalido(t):
        return None
    return t


def formatar_codigo_uc_fatura(valor: Any) -> str | None:
    """Formata código UC (ex.: 000232095503250 → 2.320.955.032-50)."""
    t = _texto(valor)
    if not t:
        return None
    if re.search(r"[.\-]", t) and parece_numero_uc_aneel(t):
        digs = _digitos_uc(t)
    else:
        digs = _digitos_uc(t).lstrip("0") or "0"
    if len(digs) == 12:
        return f"{digs[0]}.{digs[1:4]}.{digs[4:7]}.{digs[7:10]}-{digs[10:12]}"
    if len(digs) == 11:
        return f"{digs[0:3]}.{digs[3:6]}.{digs[6:9]}-{digs[9:11]}"
    if len(digs) > 12:
        digs = digs[-12:]
        return f"{digs[0]}.{digs[1:4]}.{digs[4:7]}.{digs[7:10]}-{digs[10:12]}"
    if re.search(r"[.\-]", t) and len(digs) >= 9:
        return t
    if len(digs) >= 9:
        digs = digs.zfill(11)[-11:]
        return f"{digs[0:3]}.{digs[3:6]}.{digs[6:9]}-{digs[9:11]}"
    if t.isdigit():
        return _sem_zeros_esquerda(t)
    return t


def nome_coletiva_exibicao(nome_apelido: Any, nome_cadastro: Any) -> str:
    """Título da conta coletiva: apelido do usuário ou nome do cadastro (titular)."""
    for valor in (nome_apelido, nome_cadastro):
        t = _texto(valor)
        if t:
            return t
    return ""


def nome_exibicao(nome_apelido: Any, nome_fatura: Any) -> str:
    """Título na lista: apelido do usuário, senão nome extraído da fatura (nunca o titular/CNPJ)."""
    fatura = sanitizar_nome_local(nome_fatura)
    for valor in (nome_apelido, fatura):
        t = _texto(valor)
        if t:
            return t
    return ""


def _codigo_uc_interno(codigo_uc: Any) -> str:
    t = _texto(codigo_uc)
    if not t:
        return ""
    return _sem_zeros_esquerda(t) if t.isdigit() else t


def _instalacao_exibicao(instalacao: Any) -> str | None:
    inst = _texto(instalacao)
    if not inst:
        return None
    return _sem_zeros_esquerda(inst) if inst.isdigit() else inst


def numeros_exibicao(
    codigo_uc: Any,
    *,
    numero_uc: Any = None,
    codigo_uc_aneel: Any = None,
    instalacao: Any = None,
    codigo_cliente: Any = None,
) -> tuple[str, str | None]:
    """Retorna (principal, secundário).

    Regra do sistema para identificar a unidade em qualquer tela:
    1. **Número da UC** (ANEEL) é a chave principal. O cadastro
       (``codigo_uc_aneel``) vem antes da fatura (``numero_uc``), porque a
       extração do PDF pode perder dígitos (ex.: 1.604.774.032-27 virava
       604.774.032-27).
    2. **Código do cliente** é a segunda opção: aparece como secundário quando
       há número da UC, ou como principal quando a unidade não tem número.
    3. **Instalação** é só auxiliar; nunca é identificador (fica à parte na interface).

    O código interno da UC é só chave técnica: último recurso quando não há
    número da UC nem código do cliente.
    """
    aneel = ""
    for valor in (codigo_uc_aneel, numero_uc):
        if parece_numero_uc_aneel(valor):
            fmt = formatar_codigo_uc_fatura(valor)
            if fmt:
                aneel = fmt
                break

    cliente = _texto(codigo_cliente) or None
    if aneel:
        return aneel, cliente
    if cliente:
        return cliente, None
    return _codigo_uc_interno(codigo_uc), None


def formatar_linha_numeros(principal: str, secundario: str | None) -> str:
    if secundario:
        return f"{principal} · {secundario}"
    return principal
