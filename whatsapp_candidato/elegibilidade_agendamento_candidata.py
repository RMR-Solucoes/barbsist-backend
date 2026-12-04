
"""Elegibilidade de agendamento: candidata BarbSist 07-Y.

Nao importa modelos do aplicativo, nao abre banco,
nao cria tabelas e nao envia mensagens.
Conexao e validacoes externas sao injetadas.
"""
import re
from datetime import datetime, timezone
from .horarios import normalizar_inicio

from sqlalchemy import (
    MetaData, Table, Column, Integer, String,
    Boolean, DateTime, select, bindparam, and_
)

meta = MetaData()

a = Table(
    "agendamentos", meta,
    Column("id", Integer),
    Column("barbearia_id", Integer),
    Column("cliente_id", Integer),
    Column("barbeiro_id", Integer),
    Column("servico_id", Integer),
    Column("status", String(30)),
    Column("data_hora_inicio", DateTime),
)
c = Table(
    "clientes", meta,
    Column("id", Integer),
    Column("barbearia_id", Integer),
    Column("telefone", String(40)),
    Column("ativo", Boolean),
)
b = Table(
    "barbeiros", meta,
    Column("id", Integer),
    Column("barbearia_id", Integer),
    Column("ativo", Boolean),
)
s = Table(
    "servicos", meta,
    Column("id", Integer),
    Column("barbearia_id", Integer),
)
loja = Table(
    "barbearias", meta,
    Column("id", Integer),
    Column("ativa", Boolean),
)
itens = Table(
    "agendamento_servicos", meta,
    Column("agendamento_id", Integer),
    Column("servico_id", Integer),
)

servico_extra = s.alias("servico_extra")

item_invalido = (
    select(itens.c.agendamento_id)
    .select_from(
        itens.outerjoin(
            servico_extra,
            and_(
                itens.c.servico_id == servico_extra.c.id,
                servico_extra.c.barbearia_id == b.c.barbearia_id,
            )
        )
    )
    .where(
        itens.c.agendamento_id == a.c.id,
        servico_extra.c.id.is_(None),
    )
    .correlate(a, b)
    .exists()
)

consulta = (
    select(
        a.c.id.label("agendamento_id"),
        c.c.id.label("cliente_id"),
        c.c.telefone.label("telefone_atual"),
        a.c.status.label("status_atual"),
        a.c.data_hora_inicio.label("inicio_atual"),
    )
    .select_from(
        a.join(c, a.c.cliente_id == c.c.id)
         .join(b, a.c.barbeiro_id == b.c.id)
         .join(s, a.c.servico_id == s.c.id)
         .join(
             loja,
             and_(
                 loja.c.id == c.c.barbearia_id,
                 loja.c.id == b.c.barbearia_id,
                 loja.c.id == s.c.barbearia_id,
             )
         )
    )
    .where(
        a.c.id == bindparam("p_agendamento"),
        a.c.barbearia_id == bindparam("p_barbearia"),
        c.c.id == bindparam("p_cliente"),
        loja.c.id == bindparam("p_barbearia"),
        loja.c.ativa.is_(True),
        c.c.ativo.is_(True),
        b.c.ativo.is_(True),
        ~item_invalido,
    )
    .limit(1)
)

def telefone_br(valor):
    digitos = re.sub(r"\D", "", str(valor or ""))
    if digitos.startswith("55") and len(digitos) in (12, 13):
        digitos = digitos[2:]
    if len(digitos) not in (10, 11):
        return None
    if digitos[:2] == "00" or digitos[2] == "0":
        return None
    return "55" + digitos


def verificar_agendamento(conexao, tarefa, agora):
    """Retorna True, False ou None para uso com Evidencias.

    False: vinculo, telefone, status ou horario invalido.
    None: consulta falhou ou dado temporal inconclusivo.
    """
    try:
        ids = ("barbearia_id", "cliente_id", "agendamento_id")
        if any(
            type(tarefa.get(campo)) is not int
            or tarefa[campo] <= 0
            for campo in ids
        ):
            return False

        resultado = conexao.execute(
            consulta,
            {
                "p_barbearia": tarefa["barbearia_id"],
                "p_cliente": tarefa["cliente_id"],
                "p_agendamento": tarefa["agendamento_id"],
            }
        )
        linha = resultado.mappings().first()

        if linha is None:
            return False

        if linha["agendamento_id"] != tarefa["agendamento_id"]:
            return False
        if linha["cliente_id"] != tarefa["cliente_id"]:
            return False

        if telefone_br(linha["telefone_atual"]) != telefone_br(
            tarefa.get("destinatario")
        ) or telefone_br(linha["telefone_atual"]) is None:
            return False

        if str(linha["status_atual"] or "").lower() not in (
            "agendado", "confirmado", "reagendado"
        ):
            return False

        inicio = normalizar_inicio(linha["inicio_atual"])
        anterior = normalizar_inicio(tarefa.get("inicio_agendado"))

        if (
            not isinstance(inicio, datetime)
            or not isinstance(anterior, datetime)
            or not isinstance(agora, datetime)
            or any(
                data.tzinfo is None
                for data in (inicio, anterior, agora)
            )
        ):
            return None

        # Mudanca de horario invalida mensagens antigas.
        if inicio.astimezone(timezone.utc) != anterior.astimezone(
            timezone.utc
        ):
            return False

        if inicio <= agora:
            return False

        return True

    except Exception:
        # Indisponibilidade nao equivale a revogacao.
        return None
