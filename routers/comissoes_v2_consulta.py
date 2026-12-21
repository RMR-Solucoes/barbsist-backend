"""API de consulta V2, opt-in Railway, sem rotas de escrita."""
from datetime import date
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from database import SessionLocal
from auth.permissions import admin_ou_gerente, permitir_perfis
from auth.tenant import obter_barbearia_id, validar_barbearia_ativa
from services.com12_ativacao import api_consulta_producao, esquema_pronto
from services.com20_permissoes import admin_habilitado
from services.com20_financeiro import marco_financeiro

router=APIRouter(prefix='/comissoes-v2',tags=['Comissões V2 - consulta'])
barbeiro_permitido=permitir_perfis(['barbeiro'])

def get_db_consulta():
    if not api_consulta_producao():
        raise HTTPException(404,'API de consulta indisponível')
    db=SessionLocal()
    try:
        if db.get_bind().dialect.name!='postgresql':
            raise HTTPException(503,'Ambiente de consulta indisponível')
        db.execute(text('SET TRANSACTION READ ONLY'))
        if db.execute(text('SELECT current_database()')).scalar_one()!='railway':
            raise HTTPException(503,'Ambiente de consulta indisponível')
        yield db
    finally:
        db.close()

def _q(db,sql,**p):
    return db.execute(text(sql),p)

def _serial(row):
    return {k:str(v) if isinstance(v,Decimal) else v for k,v in dict(row).items()}

def _ctx(db,u,*,pronto=True,proprio=False):
    if not api_consulta_producao():
        raise HTTPException(404,'API de consulta indisponível')
    if u.perfil not in (('barbeiro',) if proprio else ('admin','gerente')):
        raise HTTPException(403,'Perfil não autorizado')
    t=obter_barbearia_id(u)
    row=_q(db,'SELECT id FROM public.usuarios WHERE id=:u AND barbearia_id=:t AND ativo IS TRUE AND perfil=:p',
           u=u.id,t=t,p=u.perfil).mappings().one_or_none()
    if row is None:
        raise HTTPException(403,'Usuário não vinculado ao tenant')
    validar_barbearia_ativa(db,t)
    if pronto and not esquema_pronto(db):
        raise HTTPException(503,'Estrutura V2 indisponível')
    return t

@router.get('/estado')
def estado(db=Depends(get_db_consulta),u=Depends(admin_ou_gerente)):
    t=_ctx(db,u,pronto=False)
    pronto=esquema_pronto(db)
    permitido=pronto and admin_habilitado(t)
    marco=marco_financeiro(t) if permitido else None
    return {'estrutura_pronta':pronto,'operacao_homologada':marco is not None,
            'marco_financeiro':marco,'canal_financeiro':'manual' if marco is not None else None,
            'cota_disponivel':False,'ambiente':'producao','somente_consulta':not permitido,
            'administracao_habilitada':permitido,'configuracao_habilitada':permitido,'atribuicao_habilitada':permitido}

def _livro(db,t,barbeiro,competencia,limit,offset):
    if competencia is not None and competencia.day!=1:raise HTTPException(422,'Competência exige primeiro dia do mês')
    filtro='WHERE barbearia_id=:t AND (CAST(:b AS integer) IS NULL OR barbeiro_id=:b) AND (CAST(:c AS date) IS NULL OR competencia=:c)'
    p=dict(t=t,b=barbeiro,c=competencia)
    rows=_q(db,f"""SELECT id,barbeiro_id,origem,regra_id,base_calculo,valor_comissao,competencia,ocorrido_em,estorno_de_id,motivo
      FROM public.comissoes_lancamentos_v2 {filtro} ORDER BY id DESC LIMIT :lim OFFSET :off""",**p,lim=limit,off=offset).mappings().all()
    total=_q(db,f'SELECT COALESCE(sum(valor_comissao),0) FROM public.comissoes_lancamentos_v2 {filtro}',**p).scalar_one()
    return {'total_liquido':str(total),'lancamentos':[_serial(r) for r in rows],'inclui_legado':False}

@router.get('/lancamentos')
def lancamentos(barbeiro_id:int|None=Query(None,ge=1),competencia:date|None=None,
                limit:int=Query(100,ge=1,le=200),offset:int=Query(0,ge=0),
                db=Depends(get_db_consulta),u=Depends(admin_ou_gerente)):
    return _livro(db,_ctx(db,u),barbeiro_id,competencia,limit,offset)

@router.get('/minhas')
def minhas(competencia:date|None=None,limit:int=Query(100,ge=1,le=200),offset:int=Query(0,ge=0),
           db=Depends(get_db_consulta),u=Depends(barbeiro_permitido)):
    t=_ctx(db,u,proprio=True)
    b=getattr(u,'barbeiro_id',None)
    if not b or _q(db,'SELECT id FROM public.barbeiros WHERE id=:id AND barbearia_id=:t',id=b,t=t).scalar_one_or_none() is None:
        raise HTTPException(403,'Profissional não vinculado')
    return _livro(db,t,b,competencia,limit,offset)
