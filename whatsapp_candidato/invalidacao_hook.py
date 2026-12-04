
"""Invalidacao opcional candidata BarbSist 07-AP-R1.

Chave desligada por padrao.
Nao faz commit nem envio externo.
"""
import os
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from .invalidacao_whatsapp_candidata import cancelar_pendentes


def invalidar_opcional(db, barbearia_id, agendamento_id):
    ativo = os.getenv(
        "BARBSIST_WHATSAPP_OUTBOX_ATIVA", "NAO"
    ).strip().upper() == "SIM"

    if not ativo:
        return "DESATIVADO"

    if not db.in_transaction() or not db.is_active:
        raise RuntimeError("TRANSACAO_INVALIDA")

    # O chamador faz flush antes deste hook, fora do SQL opcional.
    if db.new or db.dirty or db.deleted:
        raise RuntimeError("FLUSH_OBRIGATORIO")

    try:
        with db.begin_nested():
            total = cancelar_pendentes(
                db.connection(), barbearia_id, agendamento_id
            )
        return "INVALIDADOS" if total else "SEM_PENDENTES"

    except SQLAlchemyError as erro:
        if (
            isinstance(erro, DBAPIError)
            and erro.connection_invalidated
        ):
            raise

        if not db.is_active or not db.in_transaction():
            raise

        return "FALHA_ISOLADA"
