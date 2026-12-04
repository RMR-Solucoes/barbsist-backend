
"""Elegibilidade integrada candidata BarbSist 07-Z.

Nao importa o aplicativo, nao cria conexoes,
nao acessa banco e nao envia WhatsApp.

As tabelas de consentimento e configuracao
sao propostas, ainda nao implantadas.
"""
from sqlalchemy import (
    MetaData, Table, Column, Integer, BigInteger,
    Boolean, String, select, bindparam
)
from .elegibilidade_whatsapp import (
    Evidencias, Decisao, avaliar
)
from .elegibilidade_agendamento_candidata import verificar_agendamento

meta = MetaData()

consentimentos = Table(
    "whatsapp_consentimentos_candidata", meta,
    Column("id", BigInteger),
    Column("barbearia_id", Integer),
    Column("cliente_id", Integer),
    Column("autorizado", Boolean),
    Column("revogado_em", String),
)

configuracoes = Table(
    "whatsapp_configuracoes_candidata", meta,
    Column("barbearia_id", Integer),
    Column("ativo", Boolean),
    Column("confirmacao_ativa", Boolean),
    Column("lembrete_ativo", Boolean),
    Column("numero_id_provedor", String(180)),
)

consulta_consentimento = (
    select(
        consentimentos.c.autorizado,
        consentimentos.c.revogado_em,
    )
    .where(
        consentimentos.c.barbearia_id ==
        bindparam("c_barbearia"),
        consentimentos.c.cliente_id ==
        bindparam("c_cliente"),
    )
    .limit(1)
)

consulta_configuracao = (
    select(
        configuracoes.c.ativo,
        configuracoes.c.confirmacao_ativa,
        configuracoes.c.lembrete_ativo,
        configuracoes.c.numero_id_provedor,
    )
    .where(
        configuracoes.c.barbearia_id ==
        bindparam("g_barbearia")
    )
    .limit(1)
)


def consultar_consentimento(conn, tarefa):
    try:
        linha = conn.execute(
            consulta_consentimento,
            {
                "c_barbearia": tarefa["barbearia_id"],
                "c_cliente": tarefa["cliente_id"],
            }
        ).mappings().first()

        if linha is None:
            return False

        return (
            linha["autorizado"] is True
            and linha["revogado_em"] is None
        )
    except Exception:
        return None


def consultar_configuracao(conn, tarefa):
    try:
        linha = conn.execute(
            consulta_configuracao,
            {"g_barbearia": tarefa["barbearia_id"]}
        ).mappings().first()

        if linha is None:
            return False

        tipo = tarefa.get("tipo")

        if tipo == "confirmacao":
            habilitado = linha["confirmacao_ativa"]
        elif tipo == "lembrete_24h":
            habilitado = linha["lembrete_ativo"]
        else:
            return False

        return (
            linha["ativo"] is True
            and habilitado is True
            and isinstance(
                linha["numero_id_provedor"], str
            )
            and bool(linha["numero_id_provedor"].strip())
        )
    except Exception:
        return None


def avaliar_tarefa(conn, tarefa, agora):
    """Retorna AUTORIZADO, BLOQUEADO ou ADIADO."""
    vinculo = verificar_agendamento(
        conn, tarefa, agora
    )

    consentimento = consultar_consentimento(
        conn, tarefa
    )

    configuracao = consultar_configuracao(
        conn, tarefa
    )

    return avaliar(Evidencias(
        consentimento=consentimento,
        vinculo_cliente=vinculo,
        vinculo_agendamento=vinculo,
        atendimento_ativo=vinculo,
        configuracao_ativa=configuracao,
    ))
