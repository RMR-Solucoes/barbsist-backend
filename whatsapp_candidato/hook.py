"""Outbox opcional no mesmo commit de agendamento. Sem envio externo.

Exige flush do agendamento previamente, tenant e consentimento verificados no DB.
Qualquer erro SQL da outbox isola-se por savepoint; erros de conexao propagam.
"""
import os
import re
from datetime import datetime, timezone
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError, DBAPIError

from .elegibilidade_whatsapp import Decisao
from .elegibilidade_integrada_whatsapp import avaliar_tarefa
from .outbox_whatsapp_candidata import preparar_eventos, construir_comando
from .horarios import normalizar_inicio

_VERSAO_RE = re.compile(r"^b:(\d+):a:(\d+):v:(\d+):t:(confirmacao|lembrete_24h)$")

def ativo():
    return os.getenv("BARBSIST_WHATSAPP_OUTBOX_ATIVA", "NAO").strip().upper() == "SIM"

def _proxima_versao(db, barbearia_id, agendamento_id):
    # Consulta exclusivamente as mensagens deste agendamento e estabelecimento.
    linhas = db.execute(text("""
        SELECT chave_evento FROM whatsapp_envios_candidata
        WHERE barbearia_id = :b AND agendamento_id = :a
    """), {"b": barbearia_id, "a": agendamento_id}).scalars()
    maior = 0
    for chave in linhas:
        m = _VERSAO_RE.fullmatch(str(chave or ""))
        if m and int(m.group(1)) == barbearia_id and int(m.group(2)) == agendamento_id:
            maior = max(maior, int(m.group(3)))
        elif str(chave or "").startswith(f"barbearia:{barbearia_id}:agendamento:{agendamento_id}:"):
            maior = max(maior, 1)  # Compatibilidade com chaves da candidata 07-AC.
    return maior + 1

def registrar_candidato(db, agendamento, cliente, barbearia_id):
    if not ativo():
        return "DESATIVADO"
    if not db.in_transaction() or not db.is_active:
        raise RuntimeError("TRANSACAO_INVALIDA")
    if db.new or db.dirty or db.deleted:
        raise RuntimeError("FLUSH_OBRIGATORIO")
    inicio = normalizar_inicio(agendamento.data_hora_inicio)
    if inicio is None:
        return "ADIADO_HORARIO"
    agora = datetime.now(timezone.utc)
    dados = dict(
        barbearia_id=barbearia_id, cliente_id=cliente.id,
        agendamento_id=agendamento.id, destinatario=cliente.telefone,
        inicio_agendado=inicio,
    )
    try:
        # Todo SQL opcional usa a mesma Session e o mesmo SAVEPOINT.
        with db.begin_nested():
            conexao = db.connection()
            autorizados = set()
            for tipo in ("confirmacao", "lembrete_24h"):
                decisao = avaliar_tarefa(conexao, dict(dados, tipo=tipo), agora)
                if decisao == Decisao.AUTORIZADO:
                    autorizados.add(tipo)
            if not autorizados:
                return "SEM_EVENTOS_AUTORIZADOS"
            eventos = preparar_eventos(
                barbearia_id=barbearia_id, cliente_id=cliente.id,
                agendamento_id=agendamento.id, telefone=cliente.telefone,
                inicio=inicio, agora=agora, status=agendamento.status,
                autorizado=True, configurado=True,
                versao=_proxima_versao(db, barbearia_id, agendamento.id),
            )
            quantidade = 0
            for evento in eventos:
                if evento["tipo"] not in autorizados:
                    continue
                inseridos = db.execute(construir_comando(evento)).scalar_one_or_none()
                if inseridos is not None:
                    quantidade += 1
        return "REGISTRADO" if quantidade else "SEM_EVENTOS_PROGRAMAVEIS"
    except SQLAlchemyError as erro:
        if isinstance(erro, DBAPIError) and erro.connection_invalidated:
            raise
        if not db.is_active or not db.in_transaction():
            raise
        return "FALHA_ISOLADA"
