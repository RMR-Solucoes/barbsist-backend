"""API administrativa candidata local. Nao substitui /comissoes legado."""
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from database import get_db
from auth.permissions import admin_ou_gerente, permitir_perfis
from auth.tenant import obter_barbearia_id
from services.com12_ativacao import api_local, exigir_banco_local, esquema_pronto, OPERACAO_HOMOLOGADA
from services.com12_construtor import ConstrutorLote
from services.com12_politica import Decisao
from services.com08_motor import Participacao
from services.com11_transacional import FalhaComissao
from services.contrato_com10 import Tipo

router=APIRouter(prefix='/comissoes-v2',tags=['Comissões configuráveis (candidata)'])
barbeiro_permitido=permitir_perfis(['barbeiro'])
Origem=Literal['PRODUTO','VENDA_PLANO','ATENDIMENTO_PLANO']
Modo=Literal['SEM_COMISSAO','PERCENTUAL','FIXO_UNIDADE','FIXO_EVENTO']

class Estrito(BaseModel):
    model_config=ConfigDict(extra='forbid')

class ValorRegra(Estrito):
    modo: Modo
    valor: str=Field(min_length=1,max_length=30)
    justificativa: str=Field(min_length=1,max_length=500)

class NovaRegra(ValorRegra):
    origem: Origem
    produto_id: StrictInt|None=None
    plano_id: StrictInt|None=None
    servico_id: StrictInt|None=None
    barbeiro_id: StrictInt|None=None
    tipo_venda_plano: Literal['CONTRATACAO','RENOVACAO']|None=None

class Fracao(Estrito):
    profissional_id: StrictInt
    fracao_percentual: str=Field(min_length=1,max_length=20)

class Intencao(Estrito):
    tipo: Literal['PRODUTO_COMANDA','PRODUTO_VENDA','ATENDIMENTO_PLANO','VENDA_PLANO']
    raiz_id: StrictInt
    item_id: StrictInt|None=None
    plano_id: StrictInt|None=None
    remunerar: StrictBool
    principal: StrictInt|None=None
    rateio: list[Fracao]=Field(default_factory=list,max_length=100)
    referencia_servico: str|None=None
    natureza: Literal['CONTRATACAO','RENOVACAO']|None=None

def _q(db,sql,**p):return db.execute(text(sql),p)
def _ctx(db,u,*,pronto=True,proprio=False):
    if not api_local():raise HTTPException(404,'API candidata indisponível')
    t=obter_barbearia_id(u)
    if u.perfil not in (('barbeiro',) if proprio else ('admin','gerente')):
        raise HTTPException(403,'Perfil não autorizado nesta candidata')
    try:
        exigir_banco_local(db)
        row=_q(db,"SELECT id FROM public.usuarios WHERE id=:u AND barbearia_id=:t AND ativo IS TRUE AND perfil=:p",
            u=u.id,t=t,p=u.perfil).mappings().one_or_none()
        if row is None:raise HTTPException(403,'Usuário não vinculado ao tenant')
        if pronto and not esquema_pronto(db):raise HTTPException(503,'Estrutura COM12 ainda não instalada')
    except FalhaComissao as exc:raise HTTPException(503,'Ambiente candidato indisponível') from exc
    return t

def _valor(modo,valor,origem):
    try:
        n=Decimal(valor)
        if not n.is_finite() or n<0 or n>Decimal('9999999999.9999') or n!=n.quantize(Decimal('0.0001')):
            raise ValueError()
        if modo=='SEM_COMISSAO' and n!=0:raise ValueError()
        if modo=='PERCENTUAL' and n>100:raise ValueError()
        if modo in ('FIXO_UNIDADE','FIXO_EVENTO') and n!=n.quantize(Decimal('0.01')):raise ValueError()
        if modo=='FIXO_UNIDADE' and origem!='PRODUTO':raise ValueError()
        return n
    except (ValueError,InvalidOperation) as exc:raise HTTPException(422,'Valor incompatível com a modalidade') from exc

def _regra_dados(d):
    esc={k:getattr(d,k) for k in ('produto_id','plano_id','servico_id','barbeiro_id','tipo_venda_plano')}
    for k,v in esc.items():
        if k!='tipo_venda_plano' and v is not None and v<=0:raise HTTPException(422,'Identificador inválido')
    if d.origem=='PRODUTO' and any(esc[k] is not None for k in ('plano_id','servico_id','tipo_venda_plano')):
        raise HTTPException(422,'Escopo incompatível com produto')
    if d.origem=='VENDA_PLANO' and any(esc[k] is not None for k in ('produto_id','servico_id')):
        raise HTTPException(422,'Escopo incompatível com venda de plano')
    if d.origem=='ATENDIMENTO_PLANO' and any(esc[k] is not None for k in ('produto_id','tipo_venda_plano')):
        raise HTTPException(422,'Escopo incompatível com atendimento')
    return esc

BASE={'PRODUTO':'SUBTOTAL_CONFIRMADO','VENDA_PLANO':'VALOR_PAGO','ATENDIMENTO_PLANO':'VALOR_SERVICO_REFERENCIA'}
COLUNAS='id,origem,produto_id,plano_id,servico_id,barbeiro_id,tipo_venda_plano,modo,base,valor,versao,vigencia_inicio,vigencia_fim,justificativa'
def _serial(row):
    # Evitar conversao monetaria implicita para float.
    return {k:str(v) if isinstance(v,Decimal) else v for k,v in dict(row).items()}
def _inserir_regra(db,t,u,origem,esc,modo,valor,justificativa,versao,inicio=None):
    return _q(db,"""INSERT INTO public.regras_comissao_v2
        (barbearia_id,origem,produto_id,plano_id,servico_id,barbeiro_id,tipo_venda_plano,modo,base,valor,versao,vigencia_inicio,usuario_id,justificativa)
        VALUES (:t,:o,:produto_id,:plano_id,:servico_id,:barbeiro_id,:tipo_venda_plano,:modo,:base,:valor,:v,
          COALESCE(CAST(:inicio AS timestamptz),statement_timestamp()),:u,:j) RETURNING id""",
        t=t,u=u,o=origem,modo=modo,base=BASE[origem],valor=valor,v=versao,inicio=inicio,j=justificativa,**esc).scalar_one()
def _commit(db,f):
    try:
        result=f();db.commit();return result
    except HTTPException:
        db.rollback();raise
    except (FalhaComissao,ValueError,IntegrityError) as exc:
        db.rollback();raise HTTPException(409,'Operação incompatível com regras, vínculos ou estado atual') from exc
    except Exception:
        db.rollback();raise

@router.get('/estado')
def estado(db=Depends(get_db),u=Depends(admin_ou_gerente)):
    _ctx(db,u,pronto=False)
    return {'estrutura_pronta':esquema_pronto(db),'operacao_homologada':OPERACAO_HOMOLOGADA,'cota_disponivel':False,'ambiente':'local'}

@router.get('/regras')
def regras(db=Depends(get_db),u=Depends(admin_ou_gerente),limit:int=Query(100,ge=1,le=200),offset:int=Query(0,ge=0)):
    t=_ctx(db,u)
    # COLUNAS e SQL fixos, parâmetros de entrada somente bind.
    rows=_q(db,f'SELECT {COLUNAS} FROM public.regras_comissao_v2 WHERE barbearia_id=:t ORDER BY id DESC LIMIT :lim OFFSET :off',t=t,lim=limit,off=offset).mappings().all()
    return [_serial(r) for r in rows]

@router.post('/regras',status_code=201)
def criar_regra(d:NovaRegra,db=Depends(get_db),u=Depends(admin_ou_gerente)):
    t=_ctx(db,u);esc=_regra_dados(d);v=_valor(d.modo,d.valor,d.origem)
    def executar():
        _q(db,'SELECT id FROM public.barbearias WHERE id=:t FOR NO KEY UPDATE',t=t)
        return {'id':_inserir_regra(db,t,u.id,d.origem,esc,d.modo,v,d.justificativa,1)}
    return _commit(db,executar)

@router.post('/regras/{regra_id}/versao',status_code=201)
def nova_versao(regra_id:int,d:ValorRegra,db=Depends(get_db),u=Depends(admin_ou_gerente)):
    t=_ctx(db,u)
    def executar():
        _q(db,'SELECT id FROM public.barbearias WHERE id=:t FOR NO KEY UPDATE',t=t)
        r=_q(db,f'SELECT {COLUNAS} FROM public.regras_comissao_v2 WHERE id=:id AND barbearia_id=:t AND vigencia_fim IS NULL FOR UPDATE',id=regra_id,t=t).mappings().one_or_none()
        if r is None:raise HTTPException(404,'Regra vigente não encontrada')
        v=_valor(d.modo,d.valor,r['origem'])
        fim=_q(db,"UPDATE public.regras_comissao_v2 SET vigencia_fim=statement_timestamp() WHERE id=:id AND barbearia_id=:t RETURNING vigencia_fim",id=regra_id,t=t).scalar_one()
        esc={k:r[k] for k in ('produto_id','plano_id','servico_id','barbeiro_id','tipo_venda_plano')}
        return {'id':_inserir_regra(db,t,u.id,r['origem'],esc,d.modo,v,d.justificativa,r['versao']+1,fim)}
    return _commit(db,executar)

@router.post('/intencoes',status_code=201)
def registrar_intencao(d:Intencao,db=Depends(get_db),u=Depends(admin_ou_gerente)):
    t=_ctx(db,u)
    def executar():
        c=ConstrutorLote(db)
        dec=Decisao(d.remunerar,d.principal,tuple(Participacao(p.profissional_id,p.fracao_percentual) for p in d.rateio),d.referencia_servico,d.natureza)
        ref=None
        if d.tipo=='VENDA_PLANO':
            # Referencia manual calculada no servidor. Mercado Pago deve ter
            # sua propria integracao com a referencia persistida da cobranca.
            import models
            from services.plano_service import referencia_cobranca_assinatura
            a=db.query(models.AssinaturaCliente).filter(models.AssinaturaCliente.id==d.raiz_id,
                models.AssinaturaCliente.barbearia_id==t).with_for_update().first()
            if a is None:raise HTTPException(404,'Assinatura não encontrada')
            ref=referencia_cobranca_assinatura(a)
        return {'id':c.gravar_intencao(tenant=t,usuario_id=u.id,tipo=Tipo(d.tipo),raiz_id=d.raiz_id,
                    decisao=dec,item_id=d.item_id,plano_id=d.plano_id,referencia=ref),'referencia_pagamento':ref}
    return _commit(db,executar)

@router.get('/intencoes')
def intencoes(tipo:Literal['PRODUTO_COMANDA','PRODUTO_VENDA','ATENDIMENTO_PLANO','VENDA_PLANO'],raiz_id:int,
              db=Depends(get_db),u=Depends(admin_ou_gerente)):
    t=_ctx(db,u)
    # nome de coluna derivado exclusivamente de enum fixo.
    campo={'PRODUTO_COMANDA':'comanda_id','ATENDIMENTO_PLANO':'comanda_id','PRODUTO_VENDA':'venda_id','VENDA_PLANO':'assinatura_id'}[tipo]
    rows=_q(db,f"""SELECT DISTINCT ON (chave) id,tipo,chave,versao,item_comanda_id,item_venda_id,plano_id,referencia_pagamento,decisao,criado_em
      FROM public.comissoes_intencoes_v2 WHERE barbearia_id=:t AND tipo=:tipo AND {campo}=:r ORDER BY chave,versao DESC""",
      t=t,tipo=tipo,r=raiz_id).mappings().all()
    return [_serial(r) for r in rows]

def _livro(db,t,barbeiro,competencia,limit,offset):
    if competencia is not None and competencia.day!=1:raise HTTPException(422,'Competência exige primeiro dia do mês')
    filtro='WHERE barbearia_id=:t AND (CAST(:b AS integer) IS NULL OR barbeiro_id=:b) AND (CAST(:c AS date) IS NULL OR competencia=:c)'
    p=dict(t=t,b=barbeiro,c=competencia)
    rows=_q(db,f"""SELECT id,barbeiro_id,origem,regra_id,base_calculo,valor_comissao,competencia,ocorrido_em,estorno_de_id,motivo
      FROM public.comissoes_lancamentos_v2 {filtro} ORDER BY id DESC LIMIT :lim OFFSET :off""",**p,lim=limit,off=offset).mappings().all()
    total=_q(db,f'SELECT COALESCE(sum(valor_comissao),0) FROM public.comissoes_lancamentos_v2 {filtro}',**p).scalar_one()
    return {'total_liquido':str(total),'lancamentos':[_serial(r) for r in rows],'inclui_legado':False}

@router.get('/lancamentos')
def lancamentos(barbeiro_id:int|None=None,competencia:date|None=None,limit:int=Query(100,ge=1,le=200),offset:int=Query(0,ge=0),
                db=Depends(get_db),u=Depends(admin_ou_gerente)):
    return _livro(db,_ctx(db,u),barbeiro_id,competencia,limit,offset)

@router.get('/minhas')
def minhas(competencia:date|None=None,limit:int=Query(100,ge=1,le=200),offset:int=Query(0,ge=0),
           db=Depends(get_db),u=Depends(barbeiro_permitido)):
    t=_ctx(db,u,proprio=True)
    b=getattr(u,'barbeiro_id',None)
    if not b or _q(db,'SELECT id FROM public.barbeiros WHERE id=:id AND barbearia_id=:t',id=b,t=t).scalar_one_or_none() is None:
        raise HTTPException(403,'Profissional não vinculado')
    return _livro(db,t,b,competencia,limit,offset)
