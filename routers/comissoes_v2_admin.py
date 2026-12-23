"""API administrativa V2 produção, opt-in por barbearia. Não processa finanças."""
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from database import SessionLocal
from auth.permissions import admin_ou_gerente
from routers.comissoes_v2_consulta import _ctx as contexto_consulta, get_db_consulta
from services.com20_permissoes import tenants_admin, admin_habilitado
from services.com20_financeiro import marco_financeiro, elegivel
from services.com12_ativacao import api_consulta_producao
from services.com12_construtor import ConstrutorLote
from services.com12_politica import Decisao
from services.com08_motor import Participacao
from services.com11_transacional import FalhaComissao
from services.contrato_com10 import Tipo

router=APIRouter(prefix='/comissoes-v2',tags=['Comissões V2 - administração'])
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
def get_db_admin():
    if not tenants_admin():
        raise HTTPException(404,'Administração V2 indisponível')
    with SessionLocal() as db:
        try:
            if db.get_bind().dialect.name!='postgresql':
                raise HTTPException(503,'Ambiente V2 indisponível')
            if db.execute(text('SELECT current_database()')).scalar_one()!='railway':
                raise HTTPException(503,'Ambiente V2 indisponível')
            if db.execute(text('SHOW transaction_read_only')).scalar_one()!='off':
                raise HTTPException(503,'Sessão administrativa indisponível')
            yield db
        finally:
            db.rollback()

def _ctx(db,u):
    t=contexto_consulta(db,u)
    if not admin_habilitado(t):
        raise HTTPException(403,'Administração V2 não autorizada nesta barbearia')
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

@router.get('/regras')
def regras(db=Depends(get_db_consulta),u=Depends(admin_ou_gerente),limit:int=Query(100,ge=1,le=200),offset:int=Query(0,ge=0)):
    t=_ctx(db,u)
    # COLUNAS e SQL fixos, parâmetros de entrada somente bind.
    rows=_q(db,f'SELECT {COLUNAS} FROM public.regras_comissao_v2 WHERE barbearia_id=:t ORDER BY id DESC LIMIT :lim OFFSET :off',t=t,lim=limit,off=offset).mappings().all()
    return [_serial(r) for r in rows]

@router.post('/regras',status_code=201)
def criar_regra(d:NovaRegra,db=Depends(get_db_admin),u=Depends(admin_ou_gerente)):
    t=_ctx(db,u);esc=_regra_dados(d);v=_valor(d.modo,d.valor,d.origem)
    if not d.justificativa.strip():raise HTTPException(422,'Informe a justificativa')
    def executar():
        _q(db,'SELECT id FROM public.barbearias WHERE id=:t FOR NO KEY UPDATE',t=t)
        for campo,tabela in (('produto_id','produtos'),('plano_id','planos'),('servico_id','servicos'),('barbeiro_id','barbeiros')):
            if esc[campo] is not None and _q(db,f'SELECT id FROM public.{tabela} WHERE id=:id AND barbearia_id=:t FOR SHARE',id=esc[campo],t=t).scalar_one_or_none() is None:
                raise HTTPException(422,'Vínculo fora da barbearia autorizada')
        sql='SELECT id FROM public.regras_comissao_v2 WHERE barbearia_id=:t AND origem=:o AND vigencia_fim IS NULL AND '+ ' AND '.join(k+' IS NOT DISTINCT FROM :'+k for k in esc)+' LIMIT 1'
        if _q(db,sql,t=t,o=d.origem,**esc).scalar_one_or_none() is not None:
            raise HTTPException(409,'Ja existe regra vigente para este escopo. Use Nova versao.')
        return {'id':_inserir_regra(db,t,u.id,d.origem,esc,d.modo,v,d.justificativa,1)}
    return _commit(db,executar)

@router.post('/regras/{regra_id}/versao',status_code=201)
def nova_versao(regra_id:int,d:ValorRegra,db=Depends(get_db_admin),u=Depends(admin_ou_gerente)):
    t=_ctx(db,u)
    if not d.justificativa.strip():raise HTTPException(422,'Informe a justificativa')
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
def registrar_intencao(d:Intencao,db=Depends(get_db_admin),u=Depends(admin_ou_gerente)):
    t=_ctx(db,u)
    origem='VENDA' if d.tipo=='PRODUTO_VENDA' else 'PAGAMENTO_PLANO' if d.tipo=='VENDA_PLANO' else 'COMANDA'
    if marco_financeiro(t) is not None and not elegivel(t,origem,d.raiz_id):
        raise HTTPException(422,'Operação anterior ao marco V2. Mantida no fluxo original.')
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
                models.AssinaturaCliente.barbearia_id==t).with_for_update(of=models.AssinaturaCliente).first()
            if a is None:raise HTTPException(404,'Assinatura não encontrada')
            ref=referencia_cobranca_assinatura(a)
        return {'id':c.gravar_intencao(tenant=t,usuario_id=u.id,tipo=Tipo(d.tipo),raiz_id=d.raiz_id,
                    decisao=dec,item_id=d.item_id,plano_id=d.plano_id,referencia=ref),'referencia_pagamento':ref}
    return _commit(db,executar)

@router.get('/intencoes')
def intencoes(tipo:Literal['PRODUTO_COMANDA','PRODUTO_VENDA','ATENDIMENTO_PLANO','VENDA_PLANO'],raiz_id:int,
              db=Depends(get_db_consulta),u=Depends(admin_ou_gerente)):
    t=_ctx(db,u)
    # nome de coluna derivado exclusivamente de enum fixo.
    campo={'PRODUTO_COMANDA':'comanda_id','ATENDIMENTO_PLANO':'comanda_id','PRODUTO_VENDA':'venda_id','VENDA_PLANO':'assinatura_id'}[tipo]
    rows=_q(db,f"""SELECT DISTINCT ON (chave) id,tipo,chave,versao,item_comanda_id,item_venda_id,plano_id,referencia_pagamento,decisao,criado_em
      FROM public.comissoes_intencoes_v2 WHERE barbearia_id=:t AND tipo=:tipo AND {campo}=:r ORDER BY chave,versao DESC""",
      t=t,tipo=tipo,r=raiz_id).mappings().all()
    return [_serial(r) for r in rows]
