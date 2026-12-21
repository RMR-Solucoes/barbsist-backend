"""COM20-B: porta de produção, separada da homologação local.
Não altera cálculo, ciclo, caixa, lacre ou retorno do Mercado Pago.
"""
import os
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .com11_transacional import FLAG, PORTA, FalhaComissao, PortaTransacional

CHAVE_PRODUCAO = 'barbsist_com20_producao'
MAX_ID = 2**63-1

def marcos_financeiros(env=None):
    """Opt-in por tenant e por marcos de operações anteriores, falha fechada."""
    from .com20_permissoes import tenants_admin
    e = os.environ if env is None else env
    if e.get('BARBSIST_COM20_FINANCEIRO_PRODUCAO','').strip().upper() != 'SIM':
        return {}
    # Não mudar a política de ciclos global para soltar V2. Ela precisa
    # estar previamente ativa e homologada na produção.
    if e.get('BARBSIST_CICLOS_PAGAMENTO_OPTIN','').strip().upper() != 'SIM':
        return {}
    fuso = e.get('BARBSIST_COM12_FUSO_COMPETENCIA','').strip()
    try:
        ZoneInfo(fuso)
    except (ZoneInfoNotFoundError, ValueError):
        return {}
    admins = tenants_admin(e)
    raw = e.get('BARBSIST_COM20_FINANCEIRO_MARCOS','').strip()
    # Cada entrada: tenant:ultima_comanda:ultima_venda; zero se vazia.
    if len(raw)>10000 or not re.fullmatch(r'[1-9][0-9]{0,18}:(?:0|[1-9][0-9]{0,18}):(?:0|[1-9][0-9]{0,18})(?:,[1-9][0-9]{0,18}:(?:0|[1-9][0-9]{0,18}):(?:0|[1-9][0-9]{0,18}))*',raw):
        return {}
    result = {}
    for trecho in raw.split(','):
        t, c, v = map(int, trecho.split(':'))
        if t in result or t not in admins or max(t,c,v)>MAX_ID:
            return {}
        result[t]={'comanda':c,'venda':v}
    return result

def marco_financeiro(tenant, env=None):
    return marcos_financeiros(env).get(tenant) if type(tenant) is int else None

def elegivel(tenant, origem, raiz_id, env=None):
    marco = marco_financeiro(tenant, env)
    if marco is None or type(raiz_id) is not int or raiz_id<=0:
        return False
    if origem=='COMANDA':
        return raiz_id>marco['comanda']
    if origem=='VENDA':
        return raiz_id>marco['venda']
    # O fato é uma nova confirmação manual, não a criação da assinatura.
    return origem=='PAGAMENTO_PLANO'

class PortaProducao(PortaTransacional):
    def __init__(self, db, repositorio, *, tenant, origem, raiz_id, transacao):
        super().__init__(db, repositorio)
        self.tenant=tenant
        self.origem=origem
        self.raiz_id=raiz_id
        self.transacao=transacao

    def registrar(self, origem, entidade, itens, contexto, esperado_tenant):
        if esperado_tenant!=self.tenant or self.db.get_transaction() is not self.transacao:
            raise FalhaComissao('Sessao de producao V2 divergente')
        if origem=='PAGAMENTO_PLANO':
            # No fechamento de comanda a confirmação é uma etapa interna;
            # a origem de pagamento é validada pelo repositório homologado.
            if self.origem not in ('COMANDA','PAGAMENTO_PLANO'):
                raise FalhaComissao('Pagamento fora da porta autorizada')
            if self.origem=='PAGAMENTO_PLANO':
                if not isinstance(contexto,tuple) or len(contexto)!=3 or getattr(contexto[0],'id',None)!=self.raiz_id:
                    raise FalhaComissao('Assinatura fora da porta autorizada')
        elif origem!=self.origem or getattr(entidade,'id',None)!=self.raiz_id:
            raise FalhaComissao('Origem fora da porta autorizada')
        return super().registrar(origem, entidade, itens, contexto, esperado_tenant)

def preparar_producao(db, tenant, *, origem, raiz_id, env=None):
    """Só chamadas internas explicitamente identificadas como manuais."""
    from sqlalchemy import text
    from .com12_ativacao import (TENANT_KEY, PILOTO_KEY, local,
                                api_consulta_producao, esquema_pronto)
    from .com12_construtor import ConstrutorLote
    from .com12_repositorio import RepositorioPostgreSQL
    e=os.environ if env is None else env
    info=db.info
    if type(tenant) is not int or tenant<=0 or PILOTO_KEY in info:
        raise FalhaComissao('Contexto de producao invalido')
    if CHAVE_PRODUCAO in info:
        porta=info.get(PORTA)
        if (not isinstance(porta,PortaProducao) or porta.db is not db
            or info.get(FLAG) is not True or info.get(TENANT_KEY)!=tenant
            or porta.tenant!=tenant or porta.transacao is not db.get_transaction()
            or local(e) or not api_consulta_producao(e)
            or not elegivel(tenant, porta.origem, porta.raiz_id, e)):
            raise FalhaComissao('Sessao V2 de producao cruzou contexto ou transacao')
        if origem==porta.origem and raiz_id==porta.raiz_id:
            return True
        if porta.origem=='COMANDA' and origem=='PAGAMENTO_PLANO' and type(raiz_id) is int and raiz_id>0:
            return True
        raise FalhaComissao('Operacao nao autorizada nesta sessao V2')
    if any(k in info for k in (FLAG,PORTA,TENANT_KEY)):
        raise FalhaComissao('Sessao V2 inesperadamente vinculada')
    if local(e) or not api_consulta_producao(e) or not elegivel(tenant,origem,raiz_id,e):
        return False
    if db.get_bind().dialect.name!='postgresql':
        raise FalhaComissao('PostgreSQL obrigatorio para V2')
    if db.execute(text('SELECT current_database()')).scalar_one()!='railway':
        raise FalhaComissao('Banco fora da producao autorizada')
    if db.execute(text('SHOW transaction_read_only')).scalar_one()!='off':
        raise FalhaComissao('V2 exige transacao de escrita')
    if not esquema_pronto(db):
        raise FalhaComissao('Estrutura V2 indisponivel')
    tx=db.get_transaction()
    if tx is None:
        raise FalhaComissao('Transacao V2 ausente')
    construtor=ConstrutorLote(db)
    repo=RepositorioPostgreSQL(db,construtor,fuso_competencia=e['BARBSIST_COM12_FUSO_COMPETENCIA'].strip())
    info[PORTA]=PortaProducao(db,repo,tenant=tenant,origem=origem,raiz_id=raiz_id,transacao=tx)
    info[TENANT_KEY]=tenant
    info[CHAVE_PRODUCAO]=True
    info[FLAG]=True
    return True
