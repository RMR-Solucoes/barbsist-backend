"""Registro de devolucao integral de comanda; autorizacao explicita e sem transferencia externa."""
import json
import os
import re
from collections import defaultdict
from decimal import Decimal
from fastapi import HTTPException
from sqlalchemy import text
import models
from auth.tenant import obter_barbearia_id
from services.com08_motor import dinheiro
from services.com12_repositorio import RepositorioPostgreSQL, canon
from services.com20_financeiro import elegivel
from services.com20_estorno_operacional import estornar_lacre_operacional
from services.com20_devolucao_permissoes import identidade, exigir_autorizacao, FORMAS_MANUAIS
from services.estoque_service import devolver_estoque
from services.caixa_service import criar_movimentacao_caixa

STOCK_ORIGIN='ESTORNO_COMANDA'

def reject(msg,code=409):
    raise HTTPException(code,msg)

def devolver_comanda(db, *, comanda_id, usuario, referencia=None, motivo=None, devolucao_confirmada=False, produtos_recebidos=False, valor_confirmado=None, consulta=False):
    ident=identidade(usuario,'COMANDA',comanda_id)
    tenant=ident['barbearia_id'];uid=ident['usuario_id']
    exigir_autorizacao(db,tenant,'COMANDA',comanda_id)
    def q(sql,**p):return db.execute(text(sql),p)
    if not consulta:
        if not isinstance(referencia,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{4,93}',referencia) or referencia.upper().startswith('LAB-'):
            reject('Referencia operacional obrigatoria',422)
        if not isinstance(motivo,str) or not 3<=len(motivo)<=500 or motivo!=motivo.strip():
            reject('Motivo invalido',422)
        if devolucao_confirmada is not True or produtos_recebidos is not True:
            reject('Confirme a devolucao integral do valor e dos produtos',422)
        if not isinstance(valor_confirmado,str) or not re.fullmatch(r'[0-9]{1,12}\.[0-9]{2}',valor_confirmado):
            reject('Valor confirmado invalido',422)
    if q("""SELECT id FROM usuarios WHERE id=:u AND barbearia_id=:t AND ativo IS TRUE
               AND perfil IN ('admin','gerente') FOR SHARE""",u=uid,t=tenant).scalar_one_or_none() is None:
        reject('Perfil administrativo invalido',403)
    # Lock comanda before cash/stock and ledger. Existing close/mutation routes
    # also lock the root for eligible V2 comandas. Restrict to a proven V2 seal.
    comanda=q("""SELECT * FROM comandas WHERE id=:r AND barbearia_id=:t FOR UPDATE""",r=comanda_id,t=tenant).mappings().one_or_none()
    if comanda is None:reject('Comanda nao encontrada',404)
    if not elegivel(tenant,'COMANDA',comanda_id):
        reject('Comanda fora do marco financeiro autorizado',409)
    if comanda['status'] not in (('fechada',) if consulta else ('fechada','estornada')):
        reject('Somente comanda fechada pode ser estornada',409)
    if comanda['agendamento_id'] is not None:
        reject('Comanda vinculada a agendamento exige conciliacao')
    if q("SELECT id FROM mercado_pago_cobrancas WHERE origem_negocio='COMANDA' AND origem_id=:r FOR SHARE",r=comanda_id).first() is not None:
        reject('Comanda com cobranca online exige conciliacao')
    if str(comanda['forma_pagamento'] or '').strip().upper() not in FORMAS_MANUAIS:
        reject('Somente pagamento manual pode ser devolvido')
    if not comanda['data_fechamento'] or not comanda['forma_pagamento']:
        reject('Comanda fechada sem dados financeiros')
    def no_calculation(*a,**k):raise AssertionError('Recalculo proibido')
    repo=RepositorioPostgreSQL(db,no_calculation,fuso_competencia=os.environ['BARBSIST_COM12_FUSO_COMPETENCIA'].strip())
    sealed=repo.buscar_lacre(db,(tenant,'COMANDA',comanda_id))
    if sealed is None:reject('Comanda sem lacre V2')
    lote,fatos=sealed
    seal=q("""SELECT id,fingerprint FROM comissoes_lacres_v2 WHERE barbearia_id=:t
       AND tipo_origem='COMANDA' AND origem_id=:r FOR UPDATE""",r=comanda_id,t=tenant).mappings().one()
    items=q("SELECT * FROM itens_comanda WHERE comanda_id=:r ORDER BY id FOR SHARE",r=comanda_id).mappings().all()
    if not items:reject('Comanda sem itens')
    if any(i['tipo']!='produto' or i['produto_id'] is None or i['pago_com_plano'] is not False
           or any(i[k] is not None for k in ('servico_id','uso_plano_id','assinatura_id','plano_id','referencia_mes')) for i in items):
        reject('Comanda com servico ou plano exige politica especifica')
    if q('SELECT id FROM usos_planos WHERE comanda_id=:r FOR SHARE',r=comanda_id).first() is not None:
        reject('Comanda com usos de plano exige conciliacao')
    legacy=q('SELECT * FROM comissoes WHERE comanda_id=:r FOR SHARE',r=comanda_id).mappings().all()
    if comanda['barbeiro_id'] is None:
        # Venda da loja nao cria comissao tradicional. A ausencia e valida
        # apenas se o lacre verificado nao possuir creditos ou beneficiarios.
        if legacy or fatos or any(e.atribuicao is None or e.atribuicao.origem_venda!=0
                                  or e.atribuicao.barbeiro is not None or e.participantes
                                  for e in lote.eventos):
            reject('Venda da loja possui vinculo de comissao divergente')
    elif (len(legacy)!=1 or legacy[0]['barbearia_id']!=tenant
          or legacy[0]['barbeiro_id']!=comanda['barbeiro_id']
          or legacy[0]['valor_servico']!=0 or legacy[0]['valor_comissao']!=0):
        reject('Comissao tradicional nao comprovada como zero')
    if any(e.tipo.value!='PRODUTO_COMANDA' for e in lote.eventos) or any(t.value!='PRODUTO_COMANDA' for t,_ in lote.sem_regra):
        reject('Lacre contem origem diferente de produto em comanda')
    expected={x['id'] for x in items}
    if expected!={e.origem_id for e in lote.eventos}|{i for _,i in lote.sem_regra}:
        reject('Itens divergem do lacre original')
    by_id={x['id']:x for x in items}
    for e in lote.eventos:
        item=by_id[e.origem_id]
        if e.quantidade!=item['quantidade'] or e.base_total!=dinheiro(item['subtotal']):
            reject('Item diverge do historico lacrado')
    if comanda['barbeiro_id'] is None:
        # As origens persistidas devem corresponder aos eventos originais,
        # inclusive quando todos os creditos sao zero ou nao existe regra.
        origins=q("""SELECT * FROM public.origens_venda_produto
            WHERE comanda_id=:r ORDER BY id FOR SHARE""",r=comanda_id).mappings().all()
        by_event={e.origem_id for e in lote.eventos}
        if len(origins)!=len(by_event) or {o['item_comanda_id'] for o in origins}!=by_event:
            reject('Origens de venda da loja divergem do lacre')
        for o in origins:
            i=by_id[o['item_comanda_id']]
            if (o['barbearia_id']!=tenant or o['origem_venda']!=0 or o['barbeiro_id'] is not None
                or o['produto_id']!=i['produto_id'] or o['quantidade']!=i['quantidade']
                or dinheiro(o['subtotal'])!=dinheiro(i['subtotal'])):
                reject('Origem de produto da loja divergente')
    quantities=defaultdict(int)
    total=Decimal('0.00')
    for item in items:
        if type(item['quantidade']) is not int or item['quantidade']<=0:
            reject('Quantidade original invalida')
        subtotal=dinheiro(item['subtotal'])
        if subtotal<0:reject('Subtotal original invalido')
        total+=subtotal
        quantities[item['produto_id']]+=item['quantidade']
    if total<=0 or total!=dinheiro(comanda['total']):
        reject('Total original divergente')
    original_cash=q("""SELECT * FROM caixa WHERE barbearia_id=:t AND origem='COMANDA'
             AND referencia_id=:r FOR UPDATE""",t=tenant,r=comanda_id).mappings().all()
    if len(original_cash)!=1:reject('Entrada de caixa original ausente ou duplicada')
    cash=original_cash[0]
    if cash['tipo']!='entrada' or cash['status']!='ATIVO' or dinheiro(cash['valor'])!=total or cash['forma_pagamento']!=comanda['forma_pagamento'] or cash['movimentacao_origem_id'] is not None:
        reject('Entrada de caixa original divergente')
    linked=q("SELECT * FROM caixa WHERE movimentacao_origem_id=:c ORDER BY id FOR UPDATE",c=cash['id']).mappings().all()
    # Net stock reservations for the comanda (including removals before close).
    net=defaultdict(int)
    moves=q("""SELECT * FROM movimentacoes_estoque WHERE barbearia_id=:t AND referencia_id=:r
              AND origem IN ('COMANDA','DEVOLUCAO_COMANDA','ESTORNO_COMANDA') ORDER BY id FOR SHARE""",t=tenant,r=comanda_id).mappings().all()
    returns=[]
    for m in moves:
        n=m['quantidade'];p=m['produto_id']
        if n<=0:reject('Movimento de estoque invalido')
        if m['origem']=='COMANDA' and m['tipo']=='SAIDA' and m['saldo_anterior']-m['saldo_posterior']==n:
            net[p]+=n
        elif m['origem']=='DEVOLUCAO_COMANDA' and m['tipo']=='ENTRADA' and m['saldo_posterior']-m['saldo_anterior']==n:
            net[p]-=n
        elif m['origem']==STOCK_ORIGIN and m['tipo']=='ENTRADA' and m['saldo_posterior']-m['saldo_anterior']==n:
            returns.append(m)
        else:reject('Historico de estoque divergente')
    if any(n<0 for n in net.values()) or {p:n for p,n in net.items() if n}!=dict(quantities):
        reject('Reserva de estoque nao corresponde aos itens')
    if consulta or comanda['status']=='fechada':
        negatives=q("""SELECT e.id FROM public.comissoes_lancamentos_v2 e
             JOIN public.comissoes_lancamentos_v2 c ON c.id=e.estorno_de_id AND c.barbearia_id=e.barbearia_id
             WHERE c.barbearia_id=:t AND c.lacre_id=:l FOR SHARE OF e""",t=tenant,l=seal['id']).all()
        if linked or returns or negatives:reject('Devolucao parcial ou preexistente; conciliacao obrigatoria')
    # Check tenant stock under deterministic locks even during consultation.
    # No mutations occur before positive confirmation, and POST rechecks everything.
    stock={}
    for pid,n in sorted(quantities.items()):
        produto=db.query(models.Produto).filter(models.Produto.id==pid,
            models.Produto.barbearia_id==tenant).populate_existing().with_for_update(of=models.Produto).one_or_none()
        if produto is None or produto.estoque is None or produto.estoque<0:
            reject('Produto original inexistente ou estoque invalido')
        stock[pid]=produto
    if consulta:
        return {**ident,'habilitado':True,'elegivel':True,'status':'fechada','valor_estorno':format(total,'.2f')}
    if Decimal(valor_confirmado)!=total:
        reject('Valor confirmado diverge do total original')
    evidence=canon({'tipo':'DEVOLUCAO_INTEGRAL_COMANDA','comanda_id':comanda_id,
        'caixa_original_id':cash['id'],'lacre_id':seal['id'],'fingerprint':seal['fingerprint'],
        'referencia':referencia,'motivo':motivo,'produtos_recebidos':True,'devolucao_confirmada':True})
    stock_obs='Devolucao integral '+referencia
    def ledger():
        return estornar_lacre_operacional(db,tenant=tenant,origem='COMANDA',origem_id=comanda_id,
            usuario_id=uid,motivo=motivo,referencia=referencia)
    def response(cid,e,replay):
        return {**ident,'comanda_id':comanda_id,'status':'estornada','caixa_original_id':cash['id'],
            'caixa_estorno_id':cid,'valor_estornado':format(total,'.2f'),'comissao_estornada':str(e.total),
            'estornos_comissao':list(e.ids),'reprocessado':replay,'laboratorio':False}
    if comanda['status']=='estornada':
        if len(linked)!=1:reject('Estorno sem saida de caixa unica')
        back=linked[0]
        if (back['barbearia_id'],back['origem'],back['referencia_id'],back['tipo'],back['status'],
            dinheiro(back['valor']),back['forma_pagamento'],back['usuario_id'],back['observacoes']) != (
            tenant,'ESTORNO',comanda_id,'saida','ATIVO',total,cash['forma_pagamento'],uid,evidence):
            reject('Reprocessamento de devolucao divergente')
        if len(returns)!=len(quantities) or {r['produto_id']:r['quantidade'] for r in returns}!=dict(quantities) or any(r['usuario_id']!=uid or r['observacao']!=stock_obs for r in returns):
            reject('Devolucao de estoque divergente')
        e=ledger()
        if e.estado not in ('REPROCESSADO','SEM_CREDITOS'):reject('Estorno V2 anterior inconsistente')
        return response(back['id'],e,True)
    if linked or returns:reject('Devolucao parcial ou preexistente; conciliacao obrigatoria')
    # Lock each tenant product in deterministic order, including inactive
    # products: returning physical stock does not reactivate the product.
    for pid,n in sorted(quantities.items()):
        produto=stock[pid]
        devolver_estoque(produto,n,db=db,origem=STOCK_ORIGIN,referencia_id=comanda_id,
            usuario_id=uid,observacao=stock_obs)
    # Keep the original entry ATIVO. A separate linked outgoing entry cancels
    # the net amount; setting the original ESTORNADO would subtract twice.
    movement=criar_movimentacao_caixa(db,tipo='saida',descricao=f'Devolucao integral comanda #{comanda_id}',
        valor=float(total),forma_pagamento=cash['forma_pagamento'],barbearia_id=tenant,
        origem='ESTORNO',referencia_id=comanda_id,observacoes=evidence,usuario_id=uid,
        movimentacao_origem_id=cash['id'])
    db.flush()
    q("UPDATE comandas SET status='estornada' WHERE id=:r AND barbearia_id=:t",r=comanda_id,t=tenant)
    e=ledger()
    if e.estado not in ('CRIADO','SEM_CREDITOS'):reject('Estorno V2 preexistente; conciliacao obrigatoria')
    db.flush()
    return response(movement.id,e,False)
