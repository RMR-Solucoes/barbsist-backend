"""COM12-A: persistencia PostgreSQL candidata. Nenhuma ativacao ou commit.
O construtor de lote interno (politica de atribuicao e escolha da regra) e
obrigatorio e ainda deve ser implementado/homologado antes do uso.
"""
from dataclasses import asdict
from decimal import Decimal
from enum import Enum
import hashlib
import json
from zoneinfo import ZoneInfo

from .com11_transacional import Lote, EventoValidado, FalhaComissao
from .com08_motor import Modo, Regra, Participacao, dinheiro
from .contrato_com10 import Tipo, Atribuicao, identificador, monetario

def _serial(v):
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, Enum):
        return v.value
    raise TypeError(type(v).__name__)

def canon(v):
    return json.dumps(v, default=_serial, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False, allow_nan=False)

def hash_snapshot(v):
    return hashlib.sha256(canon(v).encode('utf-8')).hexdigest()

def snapshot(lote):
    if not isinstance(lote, Lote):
        raise FalhaComissao('Lote invalido')
    d=asdict(lote)
    if not d['sem_regra']:d.pop('sem_regra')
    return json.loads(canon({'versao': 1, 'lote': d}))

def ler_snapshot(s):
    if not isinstance(s, dict) or s.get('versao') != 1 or set(s) != {'versao','lote'}:
        raise FalhaComissao('Snapshot desconhecido')
    d = dict(s['lote'])
    eventos = []
    for bruto in d['eventos']:
        e = dict(bruto)
        e['tipo'] = Tipo(e['tipo'])
        e['regra'] = Regra(Modo(e['regra']['modo']), Decimal(e['regra']['valor']))
        e['participantes'] = tuple(Participacao(**p) for p in e['participantes'])
        e['tenants_participantes'] = tuple(tuple(p) for p in e['tenants_participantes'])
        e['atribuicao'] = Atribuicao(**e['atribuicao']) if e['atribuicao'] else None
        eventos.append(EventoValidado(**e))
    d['eventos'] = tuple(eventos)
    d['sem_regra'] = tuple((Tipo(t),i) for t,i in d.get('sem_regra',()))
    l = Lote(**d)
    if snapshot(l) != s:
        raise FalhaComissao('Snapshot nao canonico')
    return l

class RepositorioPostgreSQL:
    def __init__(self, db, construtor_interno, *, fuso_competencia, sql_text=None):
        if not callable(construtor_interno):
            raise FalhaComissao('Construtor de lote interno obrigatorio')
        if sql_text is None:
            from sqlalchemy import text
            sql_text = text
        # Fuso explicito, nao inferir data historica de coluna sem timezone.
        ZoneInfo(fuso_competencia)
        self.db = db
        self.construtor = construtor_interno
        self.fuso = fuso_competencia
        self.text = sql_text

    def _sessao(self, db):
        if db is not self.db or not db.in_transaction():
            raise FalhaComissao('Mesma sessao e transacao ativa obrigatorias')

    def _q(self, sql, **p):
        self._sessao(self.db)
        return self.db.execute(self.text(sql), p)

    def _one(self, sql, **p):
        row = self._q(sql, **p).mappings().one_or_none()
        if row is None:
            raise FalhaComissao('Origem ou vinculo inexistente')
        return dict(row)

    def _root(self, origem, oid):
        identificador(oid)
        if origem=='COMANDA':
            return self._one("SELECT id,barbearia_id,barbeiro_id,cliente_id,status FROM public.comandas WHERE id=:id FOR UPDATE", id=oid)
        if origem=='VENDA':
            return self._one("SELECT id,barbearia_id,barbeiro_id,cliente_id,status FROM public.vendas WHERE id=:id FOR UPDATE", id=oid)
        if origem=='PAGAMENTO_PLANO':
            return self._one("""SELECT p.id,p.assinatura_id,p.plano_id,round(p.valor::numeric,2) AS valor,p.status,a.barbearia_id,a.cliente_id
                FROM public.pagamentos_planos p JOIN public.assinaturas_clientes a ON a.id=p.assinatura_id AND a.cliente_id=p.cliente_id
                JOIN public.planos pl ON pl.id=p.plano_id AND pl.barbearia_id=a.barbearia_id
                WHERE p.id=:id FOR UPDATE OF p,a""",id=oid)
        raise FalhaComissao('Origem invalida')

    def _confirmar(self, lote, root):
        if root['barbearia_id']!=lote.tenant or root['id']!=lote.origem_id:
            raise FalhaComissao('Raiz de outro tenant ou origem')
        if root['status'] != ('PAGO' if lote.origem=='PAGAMENTO_PLANO' else 'fechada'):
            raise FalhaComissao('Raiz nao confirmada')

    def construir_lote_bloqueado(self, db, origem, entidade, itens, contexto):
        self._sessao(db)
        db.flush()
        raiz=self._root(origem, entidade.id)
        lote=self.construtor(db, origem, entidade, itens, contexto)
        if not isinstance(lote,Lote) or lote.origem!=origem or lote.origem_id!=entidade.id:
            raise FalhaComissao('Construtor retornou lote divergente')
        self._confirmar(lote, raiz)
        return lote

    def _evento(self, lote, e, root):
        p={'id':e.origem_id,'t':lote.tenant,'root':lote.origem_id}
        base={'origem_produto_id':None,'vendedor_plano_id':None,'uso_plano_id':None,
              'assinatura_id':None,'comanda_id':None,'item_comanda_id':None,'plano_ciclo_id':None,
              'cota_id':None}
        if e.tipo in (Tipo.PRODUTO_COMANDA,Tipo.PRODUTO_VENDA):
            if e.tipo==Tipo.PRODUTO_COMANDA:
                row=self._one("""SELECT i.id,i.produto_id,i.quantidade,round(i.subtotal::numeric,2) AS subtotal FROM public.itens_comanda i
                    JOIN public.produtos p ON p.id=i.produto_id AND p.barbearia_id=:t
                    WHERE i.id=:id AND i.comanda_id=:root AND i.tipo='produto' FOR SHARE OF i,p""",**p)
            else:
                row=self._one("""SELECT i.id,i.produto_id,i.quantidade,round(i.subtotal::numeric,2) AS subtotal FROM public.itens_venda i
                    JOIN public.produtos p ON p.id=i.produto_id AND p.barbearia_id=:t
                    WHERE i.id=:id AND i.venda_id=:root FOR SHARE OF i,p""",**p)
            if row['quantidade']!=e.quantidade or dinheiro(row['subtotal'])!=e.base_total:
                raise FalhaComissao('Item mudou')
            if e.atribuicao.origem_venda==1 and e.atribuicao.barbeiro!=root['barbeiro_id']:
                raise FalhaComissao('Atribuicao divergente da origem')
            base.update(produto_id=row['produto_id'])
        elif e.tipo==Tipo.VENDA_PLANO:
            if dinheiro(root['valor'])!=e.base_total:
                raise FalhaComissao('Pagamento mudou')
            # O contrato COM11 ainda nao carrega natureza contratacao/renovacao.
            # Exigir evidência estruturada e validada pelo futuro construtor.
            ev=json.loads(lote.evidencia)
            tipo=ev.get('tipo_venda_plano')
            if tipo not in ('CONTRATACAO','RENOVACAO'):
                raise FalhaComissao('Natureza do pagamento ausente')
            base.update(plano_id=root['plano_id'], tipo_venda_plano=tipo)
        elif e.tipo==Tipo.ATENDIMENTO_PLANO:
            row=self._one("""SELECT u.id,u.assinatura_id,u.comanda_id,u.item_comanda_id,u.plano_ciclo_id,
                 u.servico_id,c.plano_id,s.preco AS preco_atual,
                 (u.data_uso >= c.periodo_inicio AND u.data_uso < c.periodo_fim) AS dentro
                 FROM public.usos_planos u JOIN public.itens_comanda i ON i.id=u.item_comanda_id AND i.uso_plano_id=u.id
                 JOIN public.plano_ciclos_clientes c ON c.id=u.plano_ciclo_id AND c.assinatura_id=u.assinatura_id AND c.barbearia_id=:t
                 JOIN public.assinaturas_clientes a ON a.id=u.assinatura_id AND a.barbearia_id=:t
                 JOIN public.comandas cmd ON cmd.id=u.comanda_id AND cmd.cliente_id=a.cliente_id AND cmd.barbearia_id=:t
                 JOIN public.pagamentos_planos p ON p.id=c.pagamento_plano_id AND p.status='PAGO'
                    AND p.assinatura_id=c.assinatura_id AND p.plano_id=c.plano_id AND p.cliente_id=a.cliente_id
                 JOIN public.servicos s ON s.id=u.servico_id AND s.barbearia_id=:t
                 WHERE u.id=:id AND u.comanda_id=:root AND i.comanda_id=:root AND i.servico_id=u.servico_id
                 AND i.tipo='servico' AND i.pago_com_plano IS TRUE
                 FOR UPDATE OF c FOR SHARE OF u,i,a,p,s""",**p)
            if row['dentro'] is not True:
                raise FalhaComissao('Uso fora do periodo pago')
            # Valor de referencia vem de evidencia comercial do construtor, nao
            # do preco atual do cadastro que pode mudar. Cota segue bloqueada.
            if e.participantes and root['barbeiro_id'] not in {x.profissional_id for x in e.participantes}:
                raise FalhaComissao('Executor ausente')
            base.update({k:row[k] for k in ('assinatura_id','comanda_id','item_comanda_id','plano_ciclo_id','servico_id','plano_id')})
            base['executor_id']=root['barbeiro_id']
            base['uso_plano_id']=row['id']
        else:
            raise FalhaComissao('Tipo nao suportado')
        return base

    def _regra(self, e, base):
        if e.regra_id is None:
            return
        origem='PRODUTO' if e.tipo in (Tipo.PRODUTO_COMANDA,Tipo.PRODUTO_VENDA) else e.tipo.value
        row=self._one("""SELECT origem,modo,valor,produto_id,plano_id,servico_id,barbeiro_id,tipo_venda_plano,
             (vigencia_inicio <= transaction_timestamp() AND (vigencia_fim IS NULL OR transaction_timestamp() < vigencia_fim)) AS vigente
             FROM public.regras_comissao_v2 WHERE id=:id AND barbearia_id=:t FOR SHARE""",id=e.regra_id,t=e.tenant)
        if row['origem']!=origem or row['modo']!=e.regra.modo.value or Decimal(row['valor'])!=e.regra.valor or row['vigente'] is not True:
            raise FalhaComissao('Regra nao corresponde a apuracao vigente')
        for c in ('produto_id','plano_id','servico_id','tipo_venda_plano'):
            if row[c] is not None and row[c]!=base.get(c):
                raise FalhaComissao('Regra fora do escopo')
        if row['barbeiro_id'] is not None and row['barbeiro_id'] != (e.atribuicao.barbeiro if e.atribuicao is not None else base.get('executor_id')):
            raise FalhaComissao('Regra de outro profissional')

    def buscar_lacre(self, db, chave):
        self._sessao(db)
        tenant, origem, oid=chave
        identificador(tenant); identificador(oid)
        row=self._q("""SELECT id,snapshot,fingerprint,qtd_creditos,total_creditos
            FROM public.comissoes_lacres_v2 WHERE barbearia_id=:t AND tipo_origem=:origem AND origem_id=:id FOR UPDATE""",
            t=tenant,origem=origem,id=oid).mappings().one_or_none()
        if row is None:return None
        s=row['snapshot']
        if hash_snapshot(s)!=row['fingerprint']:
            raise FalhaComissao('Fingerprint divergente')
        lote=ler_snapshot(s)
        if lote.chave!=chave:raise FalhaComissao('Lacre de outra origem')
        fatos=lote.fatos()
        # Leitura dos creditos efetivamente gravados; estornos sao fatos separados.
        rows=self._q("""SELECT l.barbeiro_id,l.regra_id,l.origem,l.valor_comissao,l.base_calculo,
            COALESCE(o.item_comanda_id,o.item_venda_id,v.pagamento_plano_id,l.uso_plano_id) AS fato_id,
            CASE WHEN o.item_comanda_id IS NOT NULL THEN 'PRODUTO_COMANDA'
                 WHEN o.item_venda_id IS NOT NULL THEN 'PRODUTO_VENDA' ELSE l.origem END AS tipo
            FROM public.comissoes_lancamentos_v2 l
            LEFT JOIN public.origens_venda_produto o ON o.id=l.origem_produto_id AND o.barbearia_id=l.barbearia_id
            LEFT JOIN public.vendedores_pagamento_plano v ON v.id=l.vendedor_plano_id AND v.barbearia_id=l.barbearia_id
            WHERE l.lacre_id=:id AND l.barbearia_id=:t AND l.estorno_de_id IS NULL""",
            id=row['id'],t=tenant).mappings().all()
        bases={(e.tipo,e.origem_id):e.base_total for e in lote.eventos}
        esperado=sorted((f.tipo.value,f.origem_id,f.barbeiro_id,f.regra_id,f.valor,bases[(f.tipo,f.origem_id)]) for f in fatos)
        real=sorted((x['tipo'],x['fato_id'],x['barbeiro_id'],x['regra_id'],x['valor_comissao'],x['base_calculo']) for x in rows)
        if real!=esperado or row['qtd_creditos']!=len(fatos) or row['total_creditos']!=sum((f.valor for f in fatos),Decimal('0.00')):
            raise FalhaComissao('Lacre e livro divergentes')
        return lote,fatos

    def gravar_lote_e_lacre(self, db, lote, fatos):
        self._sessao(db)
        fatos=tuple(fatos)
        if fatos!=lote.fatos():raise FalhaComissao('Creditos nao correspondem ao motor')
        raiz=self._root(lote.origem,lote.origem_id);self._confirmar(lote,raiz)
        s=snapshot(lote)
        vinculos={}
        for e in lote.eventos:
            b=self._evento(lote,e,raiz); self._regra(e,b); vinculos[e.chave]=b
        l=self._q("""INSERT INTO public.comissoes_lacres_v2
            (barbearia_id,tipo_origem,origem_id,comanda_id,venda_id,pagamento_plano_id,assinatura_id,plano_id,snapshot,fingerprint,qtd_creditos,total_creditos)
            VALUES (:t,:origem,:id,:comanda,:venda,:pagamento,:assinatura,:plano,CAST(:s AS jsonb),:hash,:n,:total) RETURNING id""",
            t=lote.tenant,origem=lote.origem,id=lote.origem_id,
            comanda=lote.origem_id if lote.origem=='COMANDA' else None,
            venda=lote.origem_id if lote.origem=='VENDA' else None,
            pagamento=lote.origem_id if lote.origem=='PAGAMENTO_PLANO' else None,
            assinatura=raiz.get('assinatura_id'),plano=raiz.get('plano_id'),
            s=canon(s),hash=hash_snapshot(s),n=len(fatos),total=monetario(sum((f.valor for f in fatos),Decimal('0.00')))).scalar_one()
        for e in lote.eventos:
            b=vinculos[e.chave]
            if e.tipo in (Tipo.PRODUTO_COMANDA,Tipo.PRODUTO_VENDA):
                c=e.tipo==Tipo.PRODUTO_COMANDA
                b['origem_produto_id']=self._q("""INSERT INTO public.origens_venda_produto
                    (barbearia_id,item_comanda_id,item_venda_id,comanda_id,venda_id,produto_id,origem_venda,barbeiro_id,quantidade,subtotal,justificativa)
                    VALUES (:t,:ic,:iv,:c,:v,:p,:o,:b,:q,:s,:j) RETURNING id""",
                    t=e.tenant,ic=e.origem_id if c else None,iv=None if c else e.origem_id,c=lote.origem_id if c else None,v=None if c else lote.origem_id,p=b['produto_id'],
                    o=e.atribuicao.origem_venda,b=e.atribuicao.barbeiro,q=e.quantidade,s=e.base_total,j='Apuracao COM12 vinculada ao lacre').scalar_one()
            elif e.tipo==Tipo.VENDA_PLANO:
                b['vendedor_plano_id']=self._q("""INSERT INTO public.vendedores_pagamento_plano
                    (barbearia_id,pagamento_plano_id,assinatura_id,plano_id,origem_venda,barbeiro_id,tipo_venda,valor_pago,justificativa)
                    VALUES (:t,:id,:a,:p,:o,:b,:tipo,:v,:j) RETURNING id""",t=e.tenant,id=e.origem_id,a=raiz['assinatura_id'],p=raiz['plano_id'],
                    o=e.atribuicao.origem_venda,b=e.atribuicao.barbeiro,tipo=b['tipo_venda_plano'],v=e.base_total,j='Apuracao COM12 vinculada ao lacre').scalar_one()
        for f in fatos:
            e=next(e for e in lote.eventos if e.chave==(f.tenant,f.tipo.value,f.origem_id))
            b=vinculos[e.chave]
            origem='PRODUTO' if f.tipo in (Tipo.PRODUTO_COMANDA,Tipo.PRODUTO_VENDA) else f.tipo.value
            self._q("""INSERT INTO public.comissoes_lancamentos_v2
                (barbearia_id,barbeiro_id,lacre_id,regra_id,origem,origem_produto_id,vendedor_plano_id,uso_plano_id,assinatura_id,comanda_id,item_comanda_id,plano_ciclo_id,
                 base_calculo,valor_comissao,evidencia,competencia,ocorrido_em,motivo)
                VALUES (:t,:b,:l,:r,:o,:op,:vp,:u,:a,:c,:i,:ciclo,:base,:v,CAST(:ev AS jsonb),
                date_trunc('month',timezone(:fuso,transaction_timestamp()))::date,transaction_timestamp(),:m)""",
                t=f.tenant,b=f.barbeiro_id,l=l,r=f.regra_id,o=origem,op=b['origem_produto_id'],vp=b['vendedor_plano_id'],u=b['uso_plano_id'],
                a=b['assinatura_id'],c=b['comanda_id'],i=b['item_comanda_id'],ciclo=b['plano_ciclo_id'],base=e.base_total,v=f.valor,ev=canon({'fingerprint':hash_snapshot(s)}),
                fuso=self.fuso,m='Credito calculado pelo motor COM08')
        # Verifica restricoes diferidas especificas sem antecipar as demais.
        self._q('SET CONSTRAINTS public.tr_com11_lacre_confere, public.tr_com11_lanc_confere IMMEDIATE')
        self._q('SET CONSTRAINTS public.tr_com11_lacre_confere, public.tr_com11_lanc_confere DEFERRED')
        if self.buscar_lacre(db,lote.chave)!=(lote,fatos):
            raise FalhaComissao('Gravacao nao reproduz o lote')
