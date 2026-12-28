"""Acesso parametrizado ao schema independente PUSH; sem consultas Meta."""
import json
import os
from cryptography.fernet import Fernet
from sqlalchemy import text
from .core import sha, validar_inscricao


def rows(db, sql, params=None):
    return db.execute(text(sql),params or {}).mappings().all()


def row(db, sql, params=None):
    return db.execute(text(sql),params or {}).mappings().first()


def execute(db, sql, params=None):
    return db.execute(text(sql),params or {})


def fernet():
    return Fernet(os.environ["BARBSIST_PUSH_STORAGE_KEY"].encode("ascii"))


def configurar_ativo(db, shop):
    return bool(row(db,"SELECT 1 FROM bs_push_config c JOIN barbearias b ON b.id=c.barbearia_id WHERE c.barbearia_id=:b AND c.ativo AND b.ativa",{"b":shop}))


def registrar(db, dados, tipo, dono, shop=None, titular=None):
    inscr=validar_inscricao(dados)
    hash_endpoint=sha(inscr["endpoint"])
    cifra=fernet().encrypt(json.dumps(inscr,separators=(",",":")).encode()).decode()
    p={"h":hash_endpoint,"c":cifra,"t":tipo,"d":dono,"b":shop,"i":titular}
    execute(db,"""
        INSERT INTO bs_push_dispositivos(endpoint_hash,dados_cifrados,tipo,dono,barbearia_id,titular_id)
        VALUES(:h,:c,:t,:d,:b,:i) ON CONFLICT(endpoint_hash) DO NOTHING
    """,p)
    atual=row(db,"SELECT id,tipo,dono,barbearia_id,titular_id FROM bs_push_dispositivos WHERE endpoint_hash=:h FOR UPDATE",p)
    if not atual or (atual["tipo"],atual["dono"],atual["barbearia_id"],atual["titular_id"])!=(tipo,dono,shop,titular):
        raise PermissionError("Dispositivo vinculado a outro contexto. Troque a inscricao neste navegador.")
    execute(db,"UPDATE bs_push_dispositivos SET dados_cifrados=:c,ativo=true,atualizado_em=now() WHERE id=:id",{"c":cifra,"id":atual["id"]})
    return atual["id"]


def revogar(db, endpoint, tipo, dono):
    execute(db,"UPDATE bs_push_dispositivos SET ativo=false,atualizado_em=now() WHERE endpoint_hash=:h AND tipo=:t AND dono=:d",
            {"h":sha(endpoint),"t":tipo,"d":dono})


def revogar_reservas_dispositivo(db,dono):
    execute(db,"UPDATE bs_push_dispositivos SET ativo=false,atualizado_em=now() WHERE tipo='reserva' AND dono=:d AND ativo",{"d":dono})


def desvincular_invalido(db, id):
    execute(db,"UPDATE bs_push_dispositivos SET ativo=false,atualizado_em=now() WHERE id=:i",{"i":id})


def vincular_reserva(db, cap, dispositivo, dono):
    p={"a":cap["a"],"b":cap["b"],"c":cap["c"],"d":dispositivo,"dono":dono}
    # Token autoriza exclusivamente a reserva que acabou de ser criada.
    atual=row(db,"""
        SELECT a.id FROM agendamentos a JOIN bs_push_agenda_estado e ON e.agendamento_id=a.id AND e.barbearia_id=a.barbearia_id
        JOIN bs_push_config cfg ON cfg.barbearia_id=a.barbearia_id AND cfg.ativo
        WHERE a.id=:a AND a.barbearia_id=:b AND a.cliente_id=:c AND lower(coalesce(a.status,'')) IN ('agendado','confirmado','reagendado')
          AND timezone(cfg.fuso,a.data_hora_inicio)>now() FOR UPDATE OF a
    """,p)
    if not atual: raise PermissionError("Reserva indisponivel para notificacoes.")
    execute(db,"""
      INSERT INTO bs_push_reservas(barbearia_id,agendamento_id,cliente_id,dispositivo_id) VALUES(:b,:a,:c,:d)
      ON CONFLICT(barbearia_id,agendamento_id) DO NOTHING
    """,p)
    link=row(db,"""
      SELECT r.dispositivo_id,r.cliente_id,d.ativo,d.dono FROM bs_push_reservas r
      JOIN bs_push_dispositivos d ON d.id=r.dispositivo_id
      WHERE r.agendamento_id=:a AND r.barbearia_id=:b FOR UPDATE OF r
    """,p)
    if link["cliente_id"]!=cap["c"]: raise PermissionError("Reserva indisponivel.")
    if link["dispositivo_id"]!=dispositivo:
        if link["ativo"] or link["dono"]!=dono: raise PermissionError("Reserva ja possui dispositivo autorizado.")
        execute(db,"UPDATE bs_push_reservas SET dispositivo_id=:d WHERE agendamento_id=:a AND barbearia_id=:b",p)


def config(db, shop):
    r=row(db,"SELECT ativo,fuso,lembrete24,lembrete1 FROM bs_push_config WHERE barbearia_id=:b",{"b":shop})
    return dict(r) if r else {"ativo":False,"fuso":None,"lembrete24":True,"lembrete1":True}


def metricas(db, shop):
    return {r["estado"]:r["n"] for r in rows(db,"""
      SELECT estado,count(*) AS n FROM bs_push_entregas WHERE barbearia_id=:b
      AND criado_em>=now()-interval '30 days' GROUP BY estado
    """,{"b":shop})}


def selecionar_destinatarios(db,event,apenas_cliente=False,device=None):
    p={"b":event["barbearia_id"],"a":event["agendamento_id"],"c":event["cliente_id"],
       "barbeiro":event["barbeiro_id"],"somente":apenas_cliente,"d":device or 0}
    return rows(db,"""
      SELECT d.id,d.tipo,d.dados_cifrados,d.endpoint_hash
      FROM bs_push_dispositivos d
      JOIN barbearias b ON b.id=:b AND b.ativa
      JOIN bs_push_config cfg ON cfg.barbearia_id=b.id AND cfg.ativo
      WHERE d.ativo AND (:d=0 OR d.id=:d) AND (
        (NOT :somente AND d.tipo='equipe' AND d.barbearia_id=:b AND EXISTS (
          SELECT 1 FROM usuarios u WHERE u.id=d.titular_id AND u.barbearia_id=:b AND u.ativo
            AND (u.perfil IN ('admin','gerente','recepcao') OR (u.perfil='barbeiro' AND u.barbeiro_id=:barbeiro))))
        OR (d.tipo='cliente' AND d.barbearia_id=:b AND EXISTS (
          SELECT 1 FROM clientes_acessos ca JOIN clientes c ON c.id=ca.cliente_id AND c.barbearia_id=:b AND c.ativo
          WHERE ca.id=d.titular_id AND ca.barbearia_id=:b AND ca.cliente_id=:c AND ca.ativo AND ca.email_confirmado))
        OR (d.tipo='reserva' AND EXISTS (
          SELECT 1 FROM bs_push_reservas r JOIN clientes c ON c.id=r.cliente_id AND c.barbearia_id=:b AND c.ativo
          WHERE r.dispositivo_id=d.id AND r.barbearia_id=:b AND r.agendamento_id=:a AND r.cliente_id=:c))
      )
    """,p)


def destinatarios_aviso(db, shop, device=None):
    return rows(db,"""
      SELECT d.id,d.tipo,d.dados_cifrados,d.endpoint_hash FROM bs_push_dispositivos d
      JOIN usuarios u ON u.id=d.titular_id AND u.barbearia_id=d.barbearia_id AND u.ativo
      JOIN barbearias b ON b.id=u.barbearia_id AND b.ativa
      JOIN bs_push_config cfg ON cfg.barbearia_id=b.id AND cfg.ativo
      WHERE d.ativo AND d.tipo='equipe' AND d.barbearia_id=:b AND u.perfil IN ('admin','gerente') AND (:d=0 OR d.id=:d)
    """, {"b":shop,"d":device or 0})
