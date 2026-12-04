
"""Avaliador puro de elegibilidade WhatsApp.

Nao consulta banco nem envia mensagens.
As verificacoes devem vir de consultas confiaveis
executadas pelo backend no tenant correto.
"""

from dataclasses import dataclass
from enum import Enum


class Decisao(str, Enum):
    AUTORIZADO = "AUTORIZADO"
    BLOQUEADO = "BLOQUEADO"
    ADIADO = "ADIADO"


@dataclass(frozen=True)
class Evidencias:
    consentimento: bool | None
    vinculo_cliente: bool | None
    vinculo_agendamento: bool | None
    atendimento_ativo: bool | None
    configuracao_ativa: bool | None


def avaliar(evidencias):
    if not isinstance(evidencias, Evidencias):
        return Decisao.ADIADO

    valores = (
        evidencias.consentimento,
        evidencias.vinculo_cliente,
        evidencias.vinculo_agendamento,
        evidencias.atendimento_ativo,
        evidencias.configuracao_ativa,
    )

    # False representa negacao comprovada.
    # None ou valores inesperados representam
    # informacao nao confirmada ou falha de consulta.
    if any(valor is False for valor in valores):
        return Decisao.BLOQUEADO

    if not all(valor is True for valor in valores):
        return Decisao.ADIADO

    return Decisao.AUTORIZADO


def avaliar_com_consulta(consulta):
    try:
        evidencias = consulta()
    except Exception:
        return Decisao.ADIADO

    return avaliar(evidencias)
