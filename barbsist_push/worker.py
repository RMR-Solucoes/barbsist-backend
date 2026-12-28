"""Processador persistente separado do servidor HTTP. Nunca inicia sozinho."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import time
import uuid
from urllib.parse import quote
from . import core, repo

# A consulta usa o estado confirmado da agenda e o fuso explicitamente escolhido.
EVENTOS_SQL="""
 SELECT e.*, timezone(cfg.fuso,e.inicio) AS inicio_utc, cfg.lembrete24,cfg.lembrete1,b.slug
 FROM bs_push_agenda_estado e JOIN bs_push_config cfg ON cfg.barbearia_id=e.barbearia_id AND cfg.ativo
 JOIN barbearias b ON b.id=e.barbearia_id AND b.ativa
 JOIN agendamentos a ON a.id=e.agendamento_id AND a.barbearia_id=e.barbearia_id
   AND a.cliente_id IS NOT DISTINCT FROM e.cliente_id AND a.barbeiro_id IS NOT DISTINCT FROM e.barbeiro_id
   AND a.data_hora_inicio=e.inicio AND lower(coalesce(a.status,''))=e.status
"""

def planejar(db):
    agora=datetime.now(timezone.utc)
    # Recuperacao de leases: uma tentativa pode ter sido aceita antes da queda.
    repo.execute(db,"""
      UPDATE bs_push_entregas SET estado='EXPIRADO',lease=NULL,lease_ate=NULL
      WHERE estado IN ('PENDENTE','REPETIR','PROCESSANDO') AND expira_em<=now()
        AND (estado!='PROCESSANDO' OR lease_ate<=now())
    """)
    repo.execute(db,"""
      UPDATE bs_push_entregas SET estado='FALHOU',lease=NULL,lease_ate=NULL
      WHERE estado='PROCESSANDO' AND lease_ate<=now() AND tentativas>=5
    """)
    repo.execute(db,"""
      UPDATE bs_push_entregas SET estado='REPETIR',lease=NULL,lease_ate=NULL,proxima_tentativa=now()
      WHERE estado='PROCESSANDO' AND lease_ate<=now() AND tentativas<5 AND expira_em>now()
    """)
    # Apenas janelas relevantes; pagina por id em lotes sem truncar a ultima barbearia.
    cursor=0; criadas=0
    while True:
        eventos=repo.rows(db, EVENTOS_SQL+"""
          WHERE e.agendamento_id>:cursor AND e.evento!='INVALIDADO' AND (
            e.ocorrido_em>now()-interval '15 minutes'
            OR (e.status IN ('agendado','confirmado','reagendado')
                AND e.inicio BETWEEN (now() AT TIME ZONE cfg.fuso) AND (now() AT TIME ZONE cfg.fuso)+interval '25 hours'))
          ORDER BY e.agendamento_id LIMIT 200
        """,{"cursor":cursor})
        if not eventos: break
        for e in eventos:
            cursor=e["agendamento_id"]
            for tipo,expira,cliente in core.tarefas_devidas(e["evento"],e["status"],e["inicio_utc"],e["ocorrido_em"],agora,e["lembrete24"],e["lembrete1"]):
                for d in repo.selecionar_destinatarios(db,e,cliente):
                    criadas+=_fila(db,e["barbearia_id"],d["id"],tipo,expira,e["agendamento_id"],e["versao"])
    cursor=0
    while True:
        avisos=repo.rows(db,"SELECT id,barbearia_id,expira_em FROM bs_push_avisos WHERE id>:i AND expira_em>now() ORDER BY id LIMIT 200",{"i":cursor})
        if not avisos: break
        for av in avisos:
            cursor=av["id"]
            for d in repo.destinatarios_aviso(db,av["barbearia_id"]):
                criadas+=_fila(db,av["barbearia_id"],d["id"],"AVISO",av["expira_em"],aviso=av["id"])
    db.commit()
    return criadas

def _fila(db,shop,device,tipo,expira,agenda=None,versao=None,aviso=None):
    chave=f"agenda:{shop}:{agenda}:{versao}:{tipo}:{device}" if agenda is not None else f"aviso:{shop}:{aviso}:{device}"
    resultado=repo.execute(db,"""
      INSERT INTO bs_push_entregas(chave,barbearia_id,dispositivo_id,tipo,expira_em,agendamento_id,versao,aviso_id)
      VALUES(:k,:b,:d,:t,:e,:a,:v,:av) ON CONFLICT(chave) DO NOTHING
    """,{"k":chave,"b":shop,"d":device,"t":tipo,"e":expira,"a":agenda,"v":versao,"av":aviso})
    return max(0,resultado.rowcount or 0)

def reivindicar(db,dispositivo_id=None):
    token=uuid.uuid4().hex
    job=repo.row(db,"""
      WITH candidato AS (
        SELECT id FROM bs_push_entregas WHERE estado IN ('PENDENTE','REPETIR')
          AND expira_em>now() AND proxima_tentativa<=now() AND tentativas<5
          AND (:device=0 OR dispositivo_id=:device)
        ORDER BY proxima_tentativa,id LIMIT 1 FOR UPDATE SKIP LOCKED
      )
      UPDATE bs_push_entregas e SET estado='PROCESSANDO',tentativas=e.tentativas+1,
        lease=:l,lease_ate=now()+interval '2 minutes'
      FROM candidato WHERE e.id=candidato.id RETURNING e.*
    """,{"l":token,"device":dispositivo_id or 0})
    item=dict(job) if job else None
    db.commit()
    return item

def atual(db,job):
    if job["expira_em"]<=datetime.now(timezone.utc): return None,None
    if job["aviso_id"] is not None:
        av=repo.row(db,"SELECT id FROM bs_push_avisos WHERE id=:i AND barbearia_id=:b AND expira_em>now()",{"i":job["aviso_id"],"b":job["barbearia_id"]})
        ds=repo.destinatarios_aviso(db,job["barbearia_id"],job["dispositivo_id"]) if av else []
        return (dict(ds[0]),"/configuracoes") if ds else (None,None)
    e=repo.row(db,EVENTOS_SQL+" WHERE e.agendamento_id=:a AND e.barbearia_id=:b AND e.versao=:v",
               {"a":job["agendamento_id"],"b":job["barbearia_id"],"v":job["versao"]})
    if e is None: return None,None
    # Revalidar evento, janela e preferencias atuais (inclusive mudanca do fuso).
    tipos=core.tarefas_devidas(e["evento"],e["status"],e["inicio_utc"],e["ocorrido_em"],datetime.now(timezone.utc),e["lembrete24"],e["lembrete1"])
    match=next((t for t in tipos if t[0]==job["tipo"]),None)
    if match is None: return None,None
    ds=repo.selecionar_destinatarios(db,e,match[2],job["dispositivo_id"])
    if not ds: return None,None
    d=dict(ds[0])
    rota={"equipe":"/agenda","cliente":"/portal-cliente/inicio",
          "reserva":"/agendar?barbearia="+quote(e["slug"] or "",safe="")}[d["tipo"]]
    return d,rota

def concluir(db,job,estado,http=None,atraso=0,endpoint_hash=None):
    # Atualizar apenas lease vigente; um worker antigo nao sobrescreve outro.
    r=repo.execute(db,"""
      UPDATE bs_push_entregas SET estado=:s,codigo_http=:http,lease=NULL,lease_ate=NULL,
      proxima_tentativa=now()+(:atraso * interval '1 second')
      WHERE id=:i AND lease=:lease AND estado='PROCESSANDO'
    """,{"s":estado,"http":http,"atraso":atraso,"i":job["id"],"lease":job["lease"]})
    if r.rowcount==1 and estado=="INSCRICAO_INVALIDA":
        repo.execute(db,"UPDATE bs_push_dispositivos SET ativo=false,atualizado_em=now() WHERE id=:i AND endpoint_hash=:h",
                     {"i":job["dispositivo_id"],"h":endpoint_hash})
    db.commit()

def ciclo(factory,transporte,max_envios=100,dispositivo_id=None):
    with factory() as db:
        novas=planejar(db)
    finalizadas=0
    for _ in range(max_envios):
        with factory() as db:
            job=reivindicar(db,dispositivo_id)
        if not job: break
        with factory() as db:
            d,rota=atual(db,job)
            # Encerrar transacao de leitura antes de qualquer I/O de rede.
            db.rollback()
        if d is None:
            with factory() as db: concluir(db,job,"INVALIDADO")
            continue
        try:
            dados=json.loads(repo.fernet().decrypt(d["dados_cifrados"].encode()))
            ttl=int((job["expira_em"]-datetime.now(timezone.utc)).total_seconds())
            if ttl<=0:
                with factory() as db: concluir(db,job,"EXPIRADO")
                continue
            tag=core.sha(job["chave"])[:32]
            payload=core.corpo_push(job["tipo"],rota,tag)
            payload["silentWhenVisible"]=d["tipo"]=="equipe"
            status=transporte(dados,payload,ttl)
            estado,atraso=core.classificar_envio(status,job["tentativas"])
        except Exception:
            # Nunca registrar endpoint, material criptografico, token ou texto de erro externo.
            status=None;estado,atraso=core.classificar_envio(None,job["tentativas"])
        with factory() as db:
            concluir(db,job,estado,status,atraso,d["endpoint_hash"])
        finalizadas+=1
    return novas,finalizadas

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--enviar",action="store_true",help="Requer flags explicitas e credenciais Web Push")
    parser.add_argument("--planejar",action="store_true",help="Materializa fila; nao chama transporte")
    parser.add_argument("--max-envios",type=int,default=100)
    parser.add_argument("--continuo",action="store_true",help="Executar periodicamente em processo autonomo autorizado")
    parser.add_argument("--intervalo",type=int,default=30)
    args=parser.parse_args()
    if not core.flag("BARBSIST_PUSH_API_ATIVA") or not (args.enviar ^ args.planejar):
        raise SystemExit("DESATIVADO: selecione modo explicito com API habilitada.")
    if args.enviar and not core.flag("BARBSIST_PUSH_ENVIO_ATIVO"):
        raise SystemExit("ENVIOS DESATIVADOS.")
    if not 1<=args.max_envios<=500: raise SystemExit("Limite invalido.")
    if not 15<=args.intervalo<=300: raise SystemExit("Intervalo deve estar entre 15 e 300 segundos.")
    from database import SessionLocal,engine
    if engine.dialect.name!="postgresql": raise SystemExit("O worker exige PostgreSQL.")
    if args.enviar:
        from .transport import enviar,material_vapid
        material_vapid();repo.fernet()
    def executar():
        if args.enviar:
            novas,total=ciclo(SessionLocal,enviar,args.max_envios)
            print(f"PUSH | FILA_NOVA={novas} | TENTATIVAS={total}",flush=True)
        else:
            with SessionLocal() as db: novas=planejar(db)
            print(f"PUSH | FILA_NOVA={novas} | REDE=NAO",flush=True)
    if not args.continuo:
        executar();return
    print(f"WORKER_PUSH_CONTINUO | INTERVALO={args.intervalo} | ENVIO={'SIM' if args.enviar else 'NAO'}",flush=True)
    try:
        while True:
            try:executar()
            except Exception as e:
                # Nao registrar DSNs, endpoints ou dados pessoais. Repetir no proximo ciclo.
                print("WORKER_CICLO_FALHOU="+type(e).__name__,flush=True)
            time.sleep(args.intervalo)
    except KeyboardInterrupt:
        print("WORKER_PUSH_ENCERRADO",flush=True)

if __name__=="__main__":
    main()
