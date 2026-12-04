
"""Outbox candidata BarbSist 07-AC.

Nao conecta ao banco, nao cria transacao,
nao executa commit e nao envia mensagens.

O chamador deve fornecer a mesma sessao
transacional utilizada para criar o agendamento.

ATENCAO: autorizado e configurado devem vir de
consultas confiaveis; nao aceitar do navegador.
"""

from datetime import datetime, timedelta, timezone
import re

from sqlalchemy import (
    MetaData, Table, Column, BigInteger,
    Integer, String, Text, DateTime
)
from sqlalchemy.dialects.postgresql import insert

meta = MetaData()

fila = Table(
    "whatsapp_envios_candidata",
    meta,
    Column("id", BigInteger, primary_key=True),
    Column("barbearia_id", Integer),
    Column("cliente_id", Integer),
    Column("agendamento_id", Integer),
    Column("chave_evento", String(180)),
    Column("tipo", String(50)),
    Column("destinatario", String(20)),
    Column("mensagem", Text),
    Column("inicio_agendado", DateTime(timezone=True)),
    Column("programada_para", DateTime(timezone=True)),
    Column("status", String(30)),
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


def construir_comando(registro):
    comando = insert(fila).values(**registro)

    return comando.on_conflict_do_nothing(
        index_elements=[
            fila.c.barbearia_id,
            fila.c.chave_evento
        ]
    ).returning(fila.c.id)


def preparar_eventos(
    *,
    barbearia_id,
    cliente_id,
    agendamento_id,
    telefone,
    inicio,
    agora,
    status,
    autorizado,
    configurado,
    versao=1,
):
    # Ausencia de comprovacao = nenhum registro.
    if autorizado is not True or configurado is not True:
        return []

    if any(
        type(valor) is not int or valor <= 0
        for valor in (
            barbearia_id,
            cliente_id,
            agendamento_id
        )
    ):
        raise ValueError("Identificadores invalidos")

    if str(status or "").strip().lower() not in (
        "agendado", "confirmado", "reagendado"
    ):
        return []

    if not isinstance(inicio, datetime):
        raise ValueError("Inicio invalido")

    if not isinstance(agora, datetime):
        raise ValueError("Agora invalido")

    if (inicio.tzinfo is None or inicio.utcoffset() is None
            or agora.tzinfo is None or agora.utcoffset() is None):
        raise ValueError("Fuso horario obrigatorio")

    if type(versao) is not int or versao <= 0:
        raise ValueError("Versao do evento invalida")

    if inicio <= agora:
        return []

    numero = telefone_br(telefone)
    if numero is None:
        return []

    eventos = []

    def criar(tipo, programacao):
        chave = (
            f"b:{barbearia_id}:a:{agendamento_id}:"
            f"v:{versao}:t:{tipo}"
        )

        # Texto nao representa template aprovado da Meta.
        # E apenas um identificador interno de preparacao.
        return {
            "barbearia_id": barbearia_id,
            "cliente_id": cliente_id,
            "agendamento_id": agendamento_id,
            "chave_evento": chave,
            "tipo": tipo,
            "destinatario": numero,
            "mensagem": "TEMPLATE_PENDENTE",
            "inicio_agendado": inicio,
            "programada_para": programacao,
            "status": "PENDENTE",
        }

    eventos.append(criar("confirmacao", agora))

    lembrete = inicio - timedelta(hours=24)

    if lembrete > agora:
        eventos.append(criar("lembrete_24h", lembrete))

    return eventos


def registrar_na_sessao(sessao, **argumentos):
    """Nao cria transacao nem executa commit.

    Nunca chamar diretamente de endpoint publico
    sem validar tenant, consentimento e configuracao.
    """
    eventos = preparar_eventos(**argumentos)

    for evento in eventos:
        sessao.execute(construir_comando(evento))

    return len(eventos)
