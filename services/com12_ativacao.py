"""Vinculo candidato por sessao. Operacao financeira intencionalmente travada."""
import os
from decimal import Decimal
from .com08_motor import dinheiro
from .contrato_com10 import Tipo
from .com11_transacional import FLAG,PORTA,PortaTransacional,FalhaComissao
from .com12_repositorio import RepositorioPostgreSQL
from .com12_construtor import ConstrutorLote

# Alterar somente numa candidata de homologacao posterior, nunca por .env.
OPERACAO_HOMOLOGADA=False
PILOTO_VENDA_HOMOLOGADO=False
PILOTO_KEY='barbsist_com16_piloto_venda'
TENANT_KEY='barbsist_com12_tenant'
TABELAS=('regras_comissao_v2','origens_venda_produto','vendedores_pagamento_plano',
         'cotas_comissao_ciclo_v2','comissoes_lacres_v2','comissoes_lancamentos_v2','comissoes_intencoes_v2')

def local(env=None):
    e=os.environ if env is None else env
    return e.get('AMBIENTE','desenvolvimento').strip().lower() not in ('producao','production','prod') and not any(e.get(k) for k in ('RAILWAY_ENVIRONMENT_ID','RAILWAY_SERVICE_ID','VERCEL_ENV'))

def _sim(env,k):
    return env.get(k,'').strip().upper()=='SIM'

def api_local(env=None):
    e=os.environ if env is None else env
    return local(e) and _sim(e,'BARBSIST_COM12_API_LOCAL')

def api_consulta_producao(env=None):
    e=os.environ if env is None else env
    return (
        not local(e)
        and bool(e.get('RAILWAY_ENVIRONMENT_ID','').strip())
        and bool(e.get('RAILWAY_SERVICE_ID','').strip())
        and _sim(e,'BARBSIST_COM12_API_CONSULTA_PRODUCAO')
        and not _sim(e,'BARBSIST_COM12_OPERACAO_LOCAL')
        and not OPERACAO_HOMOLOGADA and not PILOTO_VENDA_HOMOLOGADO
    )

def _tenants(env):
    raw=env.get('BARBSIST_COM12_TENANTS','').strip()
    try:
        result={int(i) for i in raw.split(',') if i.strip()}
        if not result or min(result)<=0:raise ValueError()
        return result
    except ValueError as exc:raise FalhaComissao('Allowlist COM12 invalida') from exc

def preparar(db,tenant,*,env=None,origem_producao=None,raiz_id=None):
    e=os.environ if env is None else env
    if PILOTO_KEY in db.info:raise FalhaComissao('Sessao exclusiva do fechamento piloto')
    if type(tenant) is not int or tenant<=0:raise FalhaComissao('Tenant invalido')
    # COM20: nenhuma mudança na autorização local. O caminho de produção
    # requer sinal interno da rota manual e permissões próprias.
    if not local(e) and not _sim(e,'BARBSIST_COM12_OPERACAO_LOCAL'):
        from .com20_financeiro import CHAVE_PRODUCAO, preparar_producao
        if origem_producao is not None or CHAVE_PRODUCAO in db.info:
            return preparar_producao(db,tenant,origem=origem_producao,raiz_id=raiz_id,env=e)
    if not _sim(e,'BARBSIST_COM12_OPERACAO_LOCAL'):
        if db.info.get(FLAG):raise FalhaComissao('Sessao COM12 inesperadamente ativa')
        return False
    if not local(e):raise FalhaComissao('COM12 nao disponivel neste ambiente')
    if tenant not in _tenants(e):
        if db.info.get(FLAG):raise FalhaComissao('Sessao COM12 cruzou tenants')
        return False
    if not OPERACAO_HOMOLOGADA:
        raise FalhaComissao('COM12 bloqueada ate homologacao integrada')
    if db.info.get(FLAG):
        if db.info.get(TENANT_KEY)!=tenant:raise FalhaComissao('Sessao COM12 cruzou tenants')
        return True
    # Caminho preparado para futura homologacao, nao expor API de ativacao.
    exigir_banco_local(db)
    if not esquema_pronto(db):raise FalhaComissao('Schema COM12 ausente')
    if not _sim(e,'BARBSIST_CICLOS_PAGAMENTO_OPTIN'):raise FalhaComissao('Ciclos pagos ainda desativados')
    fuso=e.get('BARBSIST_COM12_FUSO_COMPETENCIA')
    if not fuso:raise FalhaComissao('Fuso de competencia obrigatorio')
    c=ConstrutorLote(db)
    r=RepositorioPostgreSQL(db,c,fuso_competencia=fuso)
    db.info[PORTA]=PortaTransacional(db,r)
    db.info[TENANT_KEY]=tenant
    db.info[FLAG]=True
    return True

def exigir_banco_local(db):
    bind=db.get_bind()
    if bind.dialect.name!='postgresql':raise FalhaComissao('PostgreSQL local obrigatorio')
    from sqlalchemy import text
    row=db.execute(text("SELECT current_database() AS banco, inet_server_addr()::text AS host")).mappings().one()
    if row['banco']!='barbsist_dev' or row['host'] not in ('127.0.0.1','::1/128','::1','127.0.0.1/32'):
        raise FalhaComissao('Banco fora do piloto local')

def esquema_pronto(db):
    from sqlalchemy import text
    return all(db.execute(text('SELECT to_regclass(:nome) IS NOT NULL'),{'nome':'public.'+t}).scalar_one() is True for t in TABELAS)


# COM16-C: porta separada, sem habilitar ciclos e sem opt-in por ambiente.
# A autorizacao desta candidata permanece False. Somente futuro executor
# local controlado podera autorizar em memoria uma venda especifica.
def _validar_piloto(env):
    if not PILOTO_VENDA_HOMOLOGADO:
        raise FalhaComissao('Piloto de venda ainda nao autorizado')
    if not local(env) or OPERACAO_HOMOLOGADA:
        raise FalhaComissao('Ambiente ou modo geral incompatível com piloto')
    if _sim(env,'BARBSIST_COM12_OPERACAO_LOCAL') or _sim(env,'BARBSIST_CICLOS_PAGAMENTO_OPTIN'):
        raise FalhaComissao('Piloto exige operacao geral e ciclos desativados')

def autorizar_piloto_venda(db, tenant, venda_id):
    _validar_piloto(os.environ)
    if type(tenant) is not int or tenant!=1 or type(venda_id) is not int or venda_id<=0:
        raise FalhaComissao('Venda/tenant fora do piloto')
    if any(k in db.info for k in (FLAG,PORTA,TENANT_KEY,PILOTO_KEY)):
        raise FalhaComissao('Sessao ja vinculada')
    exigir_banco_local(db)
    if not esquema_pronto(db):
        raise FalhaComissao('Schema COM12 ausente')
    db.info[PILOTO_KEY]=(db,venda_id)

class PortaPilotoVenda(PortaTransacional):
    def __init__(self,db,repo,venda_id):
        super().__init__(db,repo)
        self.venda_id=venda_id

    def registrar(self,origem,entidade,itens,contexto,esperado_tenant):
        if (origem!='VENDA' or esperado_tenant!=1 or
            entidade.id!=self.venda_id or entidade.barbearia_id!=1 or
            entidade.barbeiro_id!=1 or entidade.status!='fechada'):
            raise FalhaComissao('Origem fora do piloto de venda')
        if len(itens)!=1:
            raise FalhaComissao('Piloto exige exatamente um item')
        i=itens[0]
        if (i.produto_id!=2 or i.quantidade!=1 or
            dinheiro(i.subtotal)!=Decimal('35.00')):
            raise FalhaComissao('Produto, quantidade ou base fora do piloto')
        fatos=super().registrar(origem,entidade,itens,contexto,esperado_tenant)
        if len(fatos)!=1:
            raise FalhaComissao('Piloto exige exatamente um credito')
        f=fatos[0]
        if (f.tenant!=1 or f.tipo!=Tipo.PRODUTO_VENDA or f.origem_id!=i.id or
            f.barbeiro_id!=1 or f.regra_id!=1 or f.valor!=Decimal('7.00')):
            raise FalhaComissao('Credito fora do piloto; reverter transacao')
        return fatos

def preparar_venda(db,tenant,venda_id,*,origem_producao=None):
    if PILOTO_KEY not in db.info:
        return preparar(db,tenant,origem_producao=origem_producao,raiz_id=venda_id)
    _validar_piloto(os.environ)
    sessao,id_permitido=db.info[PILOTO_KEY]
    if sessao is not db or type(tenant) is not int or tenant!=1 or venda_id!=id_permitido:
        raise FalhaComissao('Venda ou sessao fora do piloto')
    exigir_banco_local(db)
    if not esquema_pronto(db):
        raise FalhaComissao('Schema COM12 ausente')
    if db.info.get(FLAG):
        porta=db.info.get(PORTA)
        if (db.info.get(TENANT_KEY)!=1 or not isinstance(porta,PortaPilotoVenda)
            or porta.db is not db or porta.venda_id!=venda_id):
            raise FalhaComissao('Porta piloto divergente')
        return True
    if any(k in db.info for k in (FLAG,PORTA,TENANT_KEY)):
        raise FalhaComissao('Sessao inconsistente')
    c=ConstrutorLote(db)
    r=RepositorioPostgreSQL(db,c,fuso_competencia='America/Sao_Paulo')
    db.info[PORTA]=PortaPilotoVenda(db,r,venda_id)
    db.info[TENANT_KEY]=1
    db.info[FLAG]=True
    return True
