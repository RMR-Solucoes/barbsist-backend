"""Devolucao integral: opt-in independente, restrito a tenant e marco COM20.
Nada e ativado por importacao, nem existe endpoint de ativacao.
"""
import os
import re
from fastapi import HTTPException
from sqlalchemy import text
from services.com20_financeiro import marcos_financeiros, elegivel
from services.com12_ativacao import esquema_pronto
from auth.tenant import obter_barbearia_id

KEY='BARBSIST_COM20_DEVOLUCAO_PRODUCAO'
TENANTS='BARBSIST_COM20_DEVOLUCAO_TENANTS'
INDEX='uq_caixa_estorno_integral_com20'
CONTRATO='DEVOLUCAO_V1'
FORMAS_MANUAIS=frozenset(('PIX','PIX_MANUAL','DINHEIRO','DEBITO','CREDITO','CARTAO_CREDITO','CARTAO_DEBITO'))

def habilitado(tenant,env=None):
    e=os.environ if env is None else env
    if type(tenant) is not int or e.get(KEY,'').strip().upper()!='SIM':
        return False
    raw=e.get(TENANTS,'').strip()
    if len(raw)>10000 or not re.fullmatch(r'[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18})*',raw):
        return False
    ids=[int(i) for i in raw.split(',')]
    marcos=marcos_financeiros(e)
    return len(ids)==len(set(ids)) and set(ids)<=set(marcos) and tenant in ids

def identidade(usuario,origem,origem_id):
    if getattr(usuario,'perfil',None) not in ('admin','gerente') or getattr(usuario,'ativo',None) is not True:
        raise HTTPException(403,'Perfil administrativo da propria barbearia obrigatorio')
    t=obter_barbearia_id(usuario)
    uid=getattr(usuario,'id',None)
    if type(t) is not int or t<=0 or type(uid) is not int or uid<=0:
        raise HTTPException(403,'Identidade administrativa invalida')
    if origem not in ('VENDA','COMANDA') or type(origem_id) is not int or not 0<origem_id<2**31:
        raise HTTPException(422,'Origem invalida')
    return {'contrato':CONTRATO,'tipo':origem,'origem_id':origem_id,'barbearia_id':t,'usuario_id':uid}

def banco_pronto(db):
    if db.get_bind().dialect.name!='postgresql':
        return False
    info=db.execute(text("""SELECT current_database(),current_setting('transaction_isolation'),
        current_setting('transaction_read_only')""")).one()
    if tuple(info)!=('railway','read committed','off') or not esquema_pronto(db):
        return False
    # Check the actual index semantics, not only its name. No DDL at runtime.
    row=db.execute(text("""SELECT i.indisunique,i.indisvalid,i.indisready,i.indisprimary,
        i.indnkeyatts,i.indnatts,pg_get_indexdef(i.indexrelid,1,true),
        pg_get_expr(i.indpred,i.indrelid),a.amname
        FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_am a ON a.oid=c.relam
        WHERE n.nspname='public' AND c.relname=:n AND i.indrelid='public.caixa'::regclass"""),{'n':INDEX}).one_or_none()
    if row is None or tuple(row[:7])!=(True,True,True,False,1,1,'movimentacao_origem_id') or row[8]!='btree':
        return False
    pred=re.sub(r'[()\s]','', (row[7] or '').replace('::text','').replace('::charactervarying','').replace('::character varying',''))
    if pred!="origem='ESTORNO'ANDmovimentacao_origem_idISNOTNULL":
        return False
    return db.execute(text("""SELECT EXISTS(SELECT 1 FROM pg_constraint
        WHERE conrelid='public.comissoes_lancamentos_v2'::regclass AND contype='u'
        AND convalidated AND pg_get_constraintdef(oid)='UNIQUE (barbearia_id, estorno_de_id)')""")).scalar_one() is True

def exigir_autorizacao(db,tenant,origem,origem_id):
    if not habilitado(tenant):
        raise HTTPException(404,'Devolucao indisponivel')
    if not elegivel(tenant,origem,origem_id):
        raise HTTPException(409,'Operacao fora do marco financeiro autorizado')
    if not banco_pronto(db):
        raise HTTPException(503,'Estrutura de devolucao indisponivel')
