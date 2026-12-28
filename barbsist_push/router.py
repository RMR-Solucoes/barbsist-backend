"""API opt-in; os perfis e tenants sao derivados das dependencias existentes."""
import os
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from database import get_db
from auth.permissions import admin_gerente_recepcao_ou_barbeiro, admin_ou_gerente, superadmin
from auth.tenant import obter_barbearia_id, obter_contexto_superadmin
from portal_cliente.security import obter_acesso_cliente
from . import core, repo

router=APIRouter(prefix="/push",tags=["Comunicacao gratuita"])

class Chaves(BaseModel):
    p256dh:str=Field(max_length=200)
    auth:str=Field(max_length=100)

class Inscricao(BaseModel):
    endpoint:str=Field(max_length=2048)
    keys:Chaves

class InscricaoReserva(Inscricao):
    capacidade:str=Field(max_length=1024)
    dispositivo:str=Field(max_length=100)

class Revogacao(BaseModel):
    endpoint:str=Field(max_length=2048)

class RevogacaoReserva(BaseModel):
    endpoint:str=Field(default="",max_length=2048)
    dispositivo:str=Field(max_length=100)
    todos:bool=False

class Configuracao(BaseModel):
    ativo:bool
    fuso:str=Field(max_length=64)
    lembrete24:bool=True
    lembrete1:bool=True

class Suporte(BaseModel):
    whatsapp:str=Field(max_length=32)

class Aviso(BaseModel):
    barbearia_id:int=Field(gt=0)
    mensagem:str=Field(min_length=1,max_length=500)

def _equipe(usuario):
    if usuario.perfil not in core.PERFIS or not usuario.ativo:
        raise HTTPException(403,"Somente equipe da barbearia; contexto de suporte nao autoriza dispositivo.")
    return obter_barbearia_id(usuario)

def _global(usuario):
    if usuario.perfil!="superadmin" or obter_contexto_superadmin(usuario) is not None:
        raise HTTPException(403,"Acesso institucional global obrigatorio.")

def _ativos(db,shop):
    if not repo.configurar_ativo(db,shop): raise HTTPException(409,"Notificacoes push nao ativadas nesta barbearia.")

def _inscrever(db, dados, tipo, dono, shop=None, titular=None, cap=None):
    try:
        id=repo.registrar(db,dados,tipo,dono,shop,titular)
        if cap is not None: repo.vincular_reserva(db,cap,id,dono)
        db.commit()
        return {"ativo":True}
    except (ValueError,KeyError,TypeError):
        db.rollback()
        raise HTTPException(422,"Inscricao invalida ou configuracao de push indisponivel.")
    except PermissionError:
        db.rollback()
        raise HTTPException(409,"Inscricao ou reserva vinculada a outro contexto.")

@router.get("/publico/chave")
def chave_publica():
    try:
        chave=core.public_key(os.getenv("BARBSIST_PUSH_VAPID_PUBLIC",""))
        repo.fernet()
    except (ValueError,KeyError): return {"disponivel":False}
    return {"disponivel":True,"chave_publica":chave}

@router.post("/equipe/inscrever")
def inscrever_equipe(dados:Inscricao, db:Session=Depends(get_db), usuario=Depends(admin_gerente_recepcao_ou_barbeiro)):
    shop=_equipe(usuario); _ativos(db,shop)
    return _inscrever(db,dados.model_dump(),"equipe",f"{shop}:{usuario.id}",shop,usuario.id)

@router.post("/cliente/inscrever")
def inscrever_cliente(dados:Inscricao, db:Session=Depends(get_db), acesso=Depends(obter_acesso_cliente)):
    shop=acesso.barbearia_id; _ativos(db,shop)
    return _inscrever(db,dados.model_dump(),"cliente",f"{shop}:{acesso.id}",shop,acesso.id)

@router.post("/reserva/inscrever")
def inscrever_reserva(dados:InscricaoReserva, db:Session=Depends(get_db)):
    try:
        cap=core.validar_capacidade(dados.capacidade); dono=core.chave_guest(dados.dispositivo)
    except (ValueError,KeyError,TypeError):
        raise HTTPException(403,"Autorizacao de reserva invalida ou expirada.")
    _ativos(db,cap["b"])
    return _inscrever(db,{"endpoint":dados.endpoint,"keys":dados.keys.model_dump()},"reserva",dono,cap=cap)

@router.post("/equipe/revogar")
def revogar_equipe(dados:Revogacao,db:Session=Depends(get_db),usuario=Depends(admin_gerente_recepcao_ou_barbeiro)):
    repo.revogar(db,dados.endpoint,"equipe",f"{_equipe(usuario)}:{usuario.id}");db.commit()
    return {"ativo":False}

@router.post("/cliente/revogar")
def revogar_cliente(dados:Revogacao,db:Session=Depends(get_db),acesso=Depends(obter_acesso_cliente)):
    repo.revogar(db,dados.endpoint,"cliente",f"{acesso.barbearia_id}:{acesso.id}");db.commit()
    return {"ativo":False}

@router.post("/reserva/revogar")
def revogar_reserva(dados:RevogacaoReserva,db:Session=Depends(get_db)):
    try: dono=core.chave_guest(dados.dispositivo)
    except (ValueError,TypeError): raise HTTPException(403,"Dispositivo invalido.")
    if dados.todos:
        # Chave secreta de convidado: so revoga inscricoes do mesmo navegador.
        repo.revogar_reservas_dispositivo(db,dono)
    elif dados.endpoint:
        repo.revogar(db,dados.endpoint,"reserva",dono)
    else:
        raise HTTPException(422,"Informe o endpoint ou revogue os avisos deste dispositivo.")
    db.commit()
    return {"ativo":False}

@router.get("/barbearia/configuracao")
def ler_config(db:Session=Depends(get_db),usuario=Depends(admin_ou_gerente)):
    shop=_equipe(usuario)
    return {**repo.config(db,shop),"estados_30d":repo.metricas(db,shop),"fusos":core.FUSOS}

@router.put("/barbearia/configuracao")
def salvar_config(dados:Configuracao,db:Session=Depends(get_db),usuario=Depends(admin_ou_gerente)):
    shop=_equipe(usuario)
    if dados.fuso not in core.FUSOS: raise HTTPException(422,"Selecione o fuso horario da barbearia.")
    repo.execute(db,"""
      INSERT INTO bs_push_config(barbearia_id,ativo,fuso,lembrete24,lembrete1) VALUES(:b,:ativo,:fuso,:lembrete24,:lembrete1)
      ON CONFLICT(barbearia_id) DO UPDATE SET ativo=EXCLUDED.ativo,fuso=EXCLUDED.fuso,lembrete24=EXCLUDED.lembrete24,lembrete1=EXCLUDED.lembrete1
    """,{"b":shop,**dados.model_dump()})
    db.commit()
    return ler_config(db,usuario)

@router.get("/equipe/suporte")
def suporte_equipe(db:Session=Depends(get_db),usuario=Depends(admin_gerente_recepcao_ou_barbeiro)):
    shop=_equipe(usuario)
    numero=repo.row(db,"SELECT whatsapp FROM bs_push_suporte WHERE id=1")
    avisos=[]
    if usuario.perfil in ("admin","gerente"):
        avisos=[dict(r) for r in repo.rows(db,"SELECT id,mensagem,criado_em FROM bs_push_avisos WHERE barbearia_id=:b AND expira_em>now() ORDER BY id DESC LIMIT 20",{"b":shop})]
    return {"whatsapp":numero["whatsapp"] if numero else "","avisos":avisos}

@router.get("/institucional/configuracao")
def suporte_global(db:Session=Depends(get_db),usuario=Depends(superadmin)):
    _global(usuario)
    item=repo.row(db,"SELECT whatsapp FROM bs_push_suporte WHERE id=1")
    return {"whatsapp":item["whatsapp"] if item else ""}

@router.put("/institucional/configuracao")
def salvar_suporte(dados:Suporte,db:Session=Depends(get_db),usuario=Depends(superadmin)):
    _global(usuario)
    numero=core.telefone_whatsapp(dados.whatsapp)
    if dados.whatsapp.strip() and not numero: raise HTTPException(422,"Numero brasileiro invalido.")
    repo.execute(db,"UPDATE bs_push_suporte SET whatsapp=:w WHERE id=1",{"w":numero});db.commit()
    return {"whatsapp":numero}

@router.post("/institucional/avisos")
def criar_aviso(dados:Aviso,db:Session=Depends(get_db),usuario=Depends(superadmin)):
    _global(usuario)
    mensagem=dados.mensagem.strip()
    if not mensagem: raise HTTPException(422,"Escreva o aviso.")
    _ativos(db,dados.barbearia_id)
    # Um aviso por barbearia, sem disparo em massa e sem envio via WhatsApp.
    created=repo.row(db,"INSERT INTO bs_push_avisos(barbearia_id,mensagem) VALUES(:b,:m) RETURNING id",
                     {"b":dados.barbearia_id,"m":mensagem})
    db.commit()
    return {"id":created["id"],"estado":"REGISTRADO"}
