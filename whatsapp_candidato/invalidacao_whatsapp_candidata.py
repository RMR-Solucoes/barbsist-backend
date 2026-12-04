
"""BarbSist 07-AG: invalidacao candidata da fila.

Nao acessa banco por conta propria.
Recebe conexao da transacao principal.
Nao executa commit ou rollback.
Nao altera mensagens em PROCESSANDO,
ACEITO_PROVEDOR, ENTREGUE ou INCERTO.
"""
from datetime import datetime, timezone
from sqlalchemy import (
    MetaData, Table, Column, Integer, BigInteger,
    String, DateTime, update, bindparam
)

meta = MetaData()

fila = Table(
    "whatsapp_envios_candidata", meta,
    Column("id", BigInteger),
    Column("barbearia_id", Integer),
    Column("agendamento_id", Integer),
    Column("inicio_agendado", DateTime(timezone=True)),
    Column("status", String(30)),
    Column("chave_evento", String(180)),
)

cancelamento = (
    update(fila)
    .where(
        fila.c.barbearia_id == bindparam("p_barbearia"),
        fila.c.agendamento_id == bindparam("p_agendamento"),
        fila.c.status == "PENDENTE",
    )
    .values(status="CANCELADO")
    .returning(fila.c.id)
)


def chave_versao(barbearia_id, agendamento_id, tipo, versao):
    if any(
        type(valor) is not int or valor <= 0
        for valor in (
            barbearia_id, agendamento_id, versao
        )
    ):
        raise ValueError("Identificador ou versao invalida")

    if tipo not in ("confirmacao", "lembrete_24h"):
        raise ValueError("Tipo nao autorizado")

    return (
        f"b:{barbearia_id}:a:{agendamento_id}:"
        f"v:{versao}:t:{tipo}"
    )


def cancelar_pendentes(conexao, barbearia_id, agendamento_id):
    if any(
        type(valor) is not int or valor <= 0
        for valor in (barbearia_id, agendamento_id)
    ):
        raise ValueError("Identificadores invalidos")

    # O chamador responde pelo commit ou rollback geral.
    resultado = conexao.execute(
        cancelamento,
        {
            "p_barbearia": barbearia_id,
            "p_agendamento": agendamento_id,
        }
    )

    return len(resultado.fetchall())


def horario_equivalente(inicio_fila, inicio_atual):
    """None significa horario inconclusivo."""
    if not all(
        isinstance(d, datetime)
        and d.tzinfo is not None
        and d.utcoffset() is not None
        for d in (inicio_fila, inicio_atual)
    ):
        return None

    return (
        inicio_fila.astimezone(timezone.utc)
        == inicio_atual.astimezone(timezone.utc)
    )
