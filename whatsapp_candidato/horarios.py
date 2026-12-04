"""Contrato temporal candidato: DATETIME ingênuo = hora civil São Paulo.

A origem histórica desse DATETIME deve ser confirmada antes de habilitar.
Somente converte data ingênua a partir de 2020, quando UTC-03 é regra local.
"""
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    FUSO_NEGOCIO = ZoneInfo("America/Sao_Paulo")
except ZoneInfoNotFoundError:
    # Windows frequentemente não possui tzdata. Fallback conservador para 2020+.
    FUSO_NEGOCIO = timezone(timedelta(hours=-3))

def normalizar_inicio(valor):
    if not isinstance(valor, datetime):
        return None
    if valor.tzinfo is None or valor.utcoffset() is None:
        if valor.year < 2020:
            return None
        return valor.replace(tzinfo=FUSO_NEGOCIO)
    return valor.astimezone(FUSO_NEGOCIO)
