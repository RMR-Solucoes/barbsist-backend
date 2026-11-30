"""Resumo de creditos para exibicao no modo legado.

Nao cria, consome ou altera creditos.
Mantem usos_disponiveis como saldo bruto.
"""

from datetime import datetime
import os

import models
from services.saldo_legado_puro import calcular_saldo_legado_puro


STATUS_RESERVA_EXIBICAO = (
    "agendado", "confirmado", "reagendado"
)


def calcular_resumo_creditos_assinatura(db, assinatura):
    if assinatura is None:
        return {
            "creditos_livres": None,
            "creditos_reservados": None,
        }

    modo = os.getenv(
        "BARBSIST_CICLOS_PAGAMENTO_OPTIN", "NAO"
    ).strip().upper()

    # Nao reinterpretar os saldos de ciclos financeiros
    # com a contabilidade simplificada do modo legado.
    if modo != "NAO":
        return {
            "creditos_livres": None,
            "creditos_reservados": None,
        }

    reservas = (
        db.query(models.Agendamento)
        .filter(
            models.Agendamento.barbearia_id
            == assinatura.barbearia_id,
            models.Agendamento.cliente_id
            == assinatura.cliente_id,
            models.Agendamento.tipo_atendimento == "plano",
            models.Agendamento.status.in_(
                STATUS_RESERVA_EXIBICAO
            ),
        )
        .all()
    )

    ids = [item.id for item in reservas]
    quantidades = {}

    if ids:
        vinculos = (
            db.query(models.AgendamentoServico)
            .filter(
                models.AgendamentoServico.agendamento_id.in_(
                    ids
                )
            )
            .all()
        )

        for vinculo in vinculos:
            aid = vinculo.agendamento_id
            quantidades[aid] = quantidades.get(aid, 0) + 1

    reservados = [
        max(1, quantidades.get(item.id, 0))
        for item in reservas
    ]

    # A mesma funcao pura utilizada pelo saldo da agenda
    # decide se a assinatura pode disponibilizar creditos.
    try:
        resumo = calcular_saldo_legado_puro(
            status=(assinatura.status or "").upper(),
            status_pagamento=(
                assinatura.status_pagamento or ""
            ).upper(),
            data_fim=assinatura.data_fim,
            data_atendimento=datetime.now(),
            usos_disponiveis=int(
                assinatura.usos_disponiveis or 0
            ),
            quantidades_reservadas=reservados,
        )
    except (ValueError, TypeError):
        # Nunca apresentar saldo disponivel presumido.
        # O valor bruto continua no campo legado.
        return {
            "creditos_livres": None,
            "creditos_reservados": sum(reservados),
        }

    return {
        "creditos_livres": resumo["creditos_livres"],
        "creditos_reservados": resumo[
            "creditos_reservados"
        ],
    }
