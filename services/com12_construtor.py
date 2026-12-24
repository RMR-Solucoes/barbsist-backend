"""Construtor e escritor de intencoes candidatos, nao expostos por API.
Chamador precisa de autenticacao e autorizacao SaaS; nenhum commit proprio.
"""
import json
from decimal import Decimal
from .com12_politica import Decisao, escolher_regra, RegraAusente, regras_possiveis
from .com12_repositorio import canon, hash_snapshot, ler_snapshot
from .com11_transacional import Lote,EventoValidado,FalhaComissao
from .com08_motor import Regra,Modo,dinheiro
from .contrato_com10 import Tipo,Atribuicao,identificador

class ConstrutorLote:
    def __init__(self, db, sql_text=None):
        self.db=db
        if sql_text is None:
            from sqlalchemy import text
            sql_text=text
        self.text=sql_text

    def q(self,sql,**p):
        if not self.db.in_transaction():
            raise FalhaComissao('Transacao obrigatoria')
        return self.db.execute(self.text(sql),p)

    def one(self,sql,**p):
        row=self.q(sql,**p).mappings().one_or_none()
        if row is None:raise FalhaComissao('Vinculo inexistente')
        return dict(row)

    def origem_item(self,tipo,root,item_id,tenant):
        identificador(root);identificador(item_id);identificador(tenant)
        if tipo==Tipo.PRODUTO_VENDA:
            return self.one("""SELECT v.id AS raiz,v.status,v.barbeiro_id,v.barbearia_id,
               i.id AS item,i.produto_id,i.quantidade,round(i.subtotal::numeric,2) AS subtotal
               FROM public.vendas v JOIN public.itens_venda i ON i.venda_id=v.id
               JOIN public.produtos p ON p.id=i.produto_id AND p.barbearia_id=v.barbearia_id
               WHERE v.id=:r AND i.id=:i AND v.barbearia_id=:t FOR UPDATE OF v FOR SHARE OF i,p""",r=root,i=item_id,t=tenant)
        if tipo==Tipo.PRODUTO_COMANDA:
            return self.one("""SELECT c.id AS raiz,c.status,c.barbeiro_id,c.barbearia_id,
               i.id AS item,i.produto_id,i.quantidade,round(i.subtotal::numeric,2) AS subtotal
               FROM public.comandas c JOIN public.itens_comanda i ON i.comanda_id=c.id
               JOIN public.produtos p ON p.id=i.produto_id AND p.barbearia_id=c.barbearia_id
               WHERE c.id=:r AND i.id=:i AND c.barbearia_id=:t AND i.tipo='produto' FOR UPDATE OF c FOR SHARE OF i,p""",r=root,i=item_id,t=tenant)
        if tipo==Tipo.ATENDIMENTO_PLANO:
            return self.one("""SELECT c.id AS raiz,c.status,c.barbeiro_id,c.barbearia_id,
              i.id AS item,i.servico_id,i.uso_plano_id,i.pago_com_plano
              FROM public.comandas c JOIN public.itens_comanda i ON i.comanda_id=c.id
              JOIN public.servicos s ON s.id=i.servico_id AND s.barbearia_id=c.barbearia_id
              WHERE c.id=:r AND i.id=:i AND c.barbearia_id=:t AND i.tipo='servico' AND i.pago_com_plano IS TRUE
              FOR UPDATE OF c FOR SHARE OF i,s""",r=root,i=item_id,t=tenant)
        raise FalhaComissao('Tipo item invalido')

    def cobrar(self, t, assinatura, plano, referencia):
        identificador(t);identificador(assinatura);identificador(plano)
        if not isinstance(referencia,str) or not referencia.strip() or len(referencia)>100 or ':' in referencia or referencia!=referencia.strip():
            raise FalhaComissao('Referencia de cobranca invalida')
        return self.one("""SELECT a.id,a.cliente_id,a.plano_id,a.plano_programado_id,a.barbearia_id,p.id AS plano_cobrado
          FROM public.assinaturas_clientes a JOIN public.planos p ON p.id=:p AND p.barbearia_id=a.barbearia_id
          WHERE a.id=:a AND a.barbearia_id=:t FOR UPDATE OF a FOR SHARE OF p""",t=t,a=assinatura,p=plano)

    def participante(self,t,id):
        identificador(id)
        self.one("SELECT id FROM public.barbeiros WHERE id=:id AND barbearia_id=:t AND ativo IS TRUE FOR SHARE",id=id,t=t)

    def _validar_decisao(self,t,tipo,d,executor=None):
        if not isinstance(d,Decisao):raise FalhaComissao('Decisao invalida')
        if tipo==Tipo.ATENDIMENTO_PLANO:
            if d.referencia_servico is None or d.natureza is not None:
                raise FalhaComissao('Referencia comercial do atendimento obrigatoria')
        elif tipo==Tipo.VENDA_PLANO:
            if d.natureza is None or d.referencia_servico is not None:
                raise FalhaComissao('Natureza do pagamento obrigatoria')
        elif d.natureza is not None or d.referencia_servico is not None:
            raise FalhaComissao('Decisao nao corresponde ao produto')
        if d.remunerar and tipo!=Tipo.VENDA_PLANO and d.principal!=executor:
            raise FalhaComissao('Principal diverge do executor/vendedor')
        for p in d.rateio:self.participante(t,p.profissional_id)

    def gravar_intencao(self,*,tenant,usuario_id,tipo,raiz_id,decisao,item_id=None,plano_id=None,referencia=None):
        """Chamador autenticado deve fornecer IDs do contexto servidor, nao do body.
        Nesta candidata somente admin/gerente ativo do proprio tenant autoriza.
        """
        identificador(tenant);identificador(usuario_id)
        self.one("""SELECT id FROM public.usuarios WHERE id=:u AND barbearia_id=:t
               AND ativo IS TRUE AND perfil IN ('admin','gerente') FOR SHARE""",u=usuario_id,t=tenant)
        tipo=Tipo(tipo)
        campos=dict(comanda_id=None,venda_id=None,item_comanda_id=None,item_venda_id=None,produto_id=None,servico_id=None,assinatura_id=None,plano_id=None,referencia_pagamento=None)
        if tipo==Tipo.VENDA_PLANO:
            if item_id is not None:raise FalhaComissao('Pagamento nao possui item')
            a=self.cobrar(tenant,raiz_id,plano_id,referencia)
            if plano_id not in (a['plano_id'],a['plano_programado_id']):
                raise FalhaComissao('Plano nao autorizado para cobranca')
            if self.q("""SELECT id FROM public.pagamentos_planos WHERE assinatura_id=:a AND referencia_mes=:ref AND status='PAGO'""",a=raiz_id,ref=referencia).mappings().first() is not None:
                raise FalhaComissao('Pagamento ja confirmado')
            self._validar_decisao(tenant,tipo,decisao)
            anterior=self.q("SELECT id FROM public.pagamentos_planos WHERE assinatura_id=:a AND status='PAGO' LIMIT 1",a=raiz_id).mappings().first()
            if decisao.natureza != ('RENOVACAO' if anterior is not None else 'CONTRATACAO'):
                raise FalhaComissao('Natureza deve corresponder ao historico de pagamentos')
            chave=f'{raiz_id}:{plano_id}:{referencia}'
            campos.update(assinatura_id=raiz_id,plano_id=plano_id,referencia_pagamento=referencia)
        else:
            row=self.origem_item(tipo,raiz_id,item_id,tenant)
            if row['status']!='aberta':raise FalhaComissao('Origem nao aberta para alterar atribuicao')
            self._validar_decisao(tenant,tipo,decisao,row['barbeiro_id'])
            chave=f'{raiz_id}:{item_id}'
            if tipo==Tipo.PRODUTO_VENDA:campos.update(venda_id=raiz_id,item_venda_id=item_id,produto_id=row['produto_id'])
            else:campos.update(comanda_id=raiz_id,item_comanda_id=item_id,produto_id=row.get('produto_id'),servico_id=row.get('servico_id'))
        return self.q("""INSERT INTO public.comissoes_intencoes_v2
          (barbearia_id,tipo,chave,versao,comanda_id,venda_id,item_comanda_id,item_venda_id,produto_id,servico_id,assinatura_id,plano_id,referencia_pagamento,barbeiro_id,usuario_id,decisao)
          SELECT :t,:tipo,:chave,COALESCE(MAX(versao),0)+1,:comanda_id,:venda_id,:item_comanda_id,:item_venda_id,:produto_id,:servico_id,:assinatura_id,:plano_id,:referencia_pagamento,:b,:u,CAST(:d AS jsonb)
          FROM public.comissoes_intencoes_v2 WHERE barbearia_id=:t AND tipo=:tipo AND chave=:chave RETURNING id""",
          t=tenant,tipo=tipo.value,chave=chave,b=decisao.principal,u=usuario_id,d=canon(decisao.json()),**campos).scalar_one()

    def _intencao(self,t,tipo,chave):
        row=self.q("""SELECT id,versao,barbeiro_id,decisao,produto_id,servico_id FROM public.comissoes_intencoes_v2
           WHERE barbearia_id=:t AND tipo=:tipo AND chave=:chave ORDER BY versao DESC LIMIT 1 FOR SHARE""",t=t,tipo=tipo.value,chave=chave).mappings().one_or_none()
        if row is None:return None,None
        d=Decisao.ler(row['decisao'])
        if d.principal!=row['barbeiro_id']:raise FalhaComissao('Intencao adulterada')
        return row,d

    def _regras(self,t,tipo):
        origem='PRODUTO' if tipo in (Tipo.PRODUTO_COMANDA,Tipo.PRODUTO_VENDA) else tipo.value
        self.one('SELECT id FROM public.barbearias WHERE id=:t FOR NO KEY UPDATE',t=t)
        return self.q("""SELECT id,modo,valor,produto_id,plano_id,servico_id,barbeiro_id,tipo_venda_plano
            FROM public.regras_comissao_v2 WHERE barbearia_id=:t AND origem=:o
            AND vigencia_inicio<=transaction_timestamp() AND (vigencia_fim IS NULL OR transaction_timestamp()<vigencia_fim)
            FOR SHARE""",t=t,o=origem).mappings().all()

    def _sem_regra(self,t,tipo,escopo):
        return not regras_possiveis(self._regras(t,tipo),escopo)

    def _evento(self,t,tipo,oid,base,qtd,dec,escopo):
        if not dec.remunerar:
            rid,regra=None,Regra(Modo.SEM_COMISSAO)
        else:
            rows=self._regras(t,tipo)
            rid,regra=escolher_regra(rows,escopo|{'barbeiro_id':dec.principal})
        remunerada=regra.modo!=Modo.SEM_COMISSAO
        # A regra sem comissao mantem a atribuicao comercial, sem creditos.
        a=None if tipo==Tipo.ATENDIMENTO_PLANO else Atribuicao(t,int(dec.remunerar),dec.principal,t if dec.remunerar else None)
        return EventoValidado(t,tipo,oid,base,qtd,rid,t if rid is not None else None,regra,dec.rateio if remunerada else (),
                   tuple((p.profissional_id,t) for p in dec.rateio) if remunerada else (),a,True)

    def __call__(self,db,origem,entidade,itens,contexto):
        if db is not self.db:raise FalhaComissao('Sessao divergente')
        eventos=[]; omitidos=[]; evid={'intencoes':[]}
        if origem=='PAGAMENTO_PLANO':
            row=self.one("""SELECT p.id,p.assinatura_id,p.plano_id,p.referencia_mes,round(p.valor::numeric,2) AS valor,p.status,a.barbearia_id
                FROM public.pagamentos_planos p JOIN public.assinaturas_clientes a
                  ON a.id=p.assinatura_id AND a.cliente_id=p.cliente_id
                WHERE p.id=:id FOR UPDATE OF p,a""",id=entidade.id)
            t=row['barbearia_id'];tipo=Tipo.VENDA_PLANO
            if row['status']!='PAGO' or not row['referencia_mes']:raise FalhaComissao('Pagamento sem referencia confirmada')
            chave=f"{row['assinatura_id']}:{row['plano_id']}:{row['referencia_mes']}"
            intent,dec=self._intencao(t,tipo,chave)
            if dec is not None:self._validar_decisao(t,tipo,dec)
            # A raiz e a assinatura ja estao bloqueadas. Em replay, um
            # pagamento posterior nao muda a natureza comercial ja lacrada.
            # O COM11 confirma mais adiante a equivalencia INTEGRAL do lote
            # reconstruido, fingerprint e creditos; nao reutilizar creditos
            # cegamente nem aceitar mudancas na regra/base/atribuicao.
            lacre=self.q("""SELECT id,snapshot,fingerprint FROM public.comissoes_lacres_v2
                WHERE barbearia_id=:t AND tipo_origem='PAGAMENTO_PLANO'
                AND origem_id=:id FOR UPDATE""",t=t,id=row['id']).mappings().one_or_none()
            if lacre is None:
                anterior=self.q("SELECT id FROM public.pagamentos_planos WHERE assinatura_id=:a AND id<>:id AND status='PAGO' LIMIT 1",a=row['assinatura_id'],id=row['id']).mappings().first()
                natureza='RENOVACAO' if anterior is not None else 'CONTRATACAO'
            else:
                if hash_snapshot(lacre['snapshot'])!=lacre['fingerprint']:
                    raise FalhaComissao('Fingerprint divergente')
                historico=ler_snapshot(lacre['snapshot'])
                if historico.chave!=(t,origem,row['id']):
                    raise FalhaComissao('Lacre de outra origem')
                natureza=json.loads(historico.evidencia).get('tipo_venda_plano')
                if natureza is None:
                    # Compatibilidade com lacre zero antigo, sem intencao
                    # nem natureza registrada. Nao adivinhar a classificacao:
                    # somente repetir se nenhuma das naturezas puder remunerar.
                    if (dec is not None or historico.eventos or
                        historico.sem_regra!=((tipo,row['id']),) or
                        any(not self._sem_regra(t,tipo,{'plano_id':row['plano_id'],'tipo_venda_plano':n})
                            for n in ('CONTRATACAO','RENOVACAO'))):
                        raise FalhaComissao('Natureza historica ausente; conciliacao obrigatoria')
                    return Lote(t,origem,row['id'],(),canon(evid),((tipo,row['id']),))
                if natureza not in ('CONTRATACAO','RENOVACAO'):
                    raise FalhaComissao('Natureza historica invalida')
            # Registrar tambem a natureza do lacre zero novo, sem intencao.
            evid.update(tipo_venda_plano=natureza)
            esc={'plano_id':row['plano_id'],'tipo_venda_plano':natureza}
            if dec is None:
                # Vendedor nao conhecido: nao confundir regra especifica possivel com ausencia.
                if not self._sem_regra(t,tipo,esc):
                    raise FalhaComissao('Atribuicao obrigatoria para pagamento com regra possivel')
                omitidos.append((tipo,row['id']))
            else:
                if dec.natureza!=natureza:raise FalhaComissao('Natureza do acordo diverge da cobranca')
                try:
                    eventos.append(self._evento(t,tipo,row['id'],dinheiro(row['valor']),1,dec,esc))
                    evid['intencoes'].append(intent['id'])
                except RegraAusente:
                    omitidos.append((tipo,row['id']))
        elif origem in ('COMANDA','VENDA'):
            t=identificador(entidade.barbearia_id)
            if origem=='COMANDA':
                rows=self.q("""SELECT id,tipo,pago_com_plano FROM public.itens_comanda WHERE comanda_id=:r
                    AND (tipo='produto' OR (tipo='servico' AND pago_com_plano IS TRUE)) ORDER BY id FOR SHARE""",r=entidade.id).mappings().all()
            else:
                rows=self.q("SELECT id,'produto' AS tipo FROM public.itens_venda WHERE venda_id=:r ORDER BY id FOR SHARE",r=entidade.id).mappings().all()
            for i in rows:
                tipo=Tipo.PRODUTO_VENDA if origem=='VENDA' else Tipo.PRODUTO_COMANDA if i['tipo']=='produto' else Tipo.ATENDIMENTO_PLANO
                row=self.origem_item(tipo,entidade.id,i['id'],t)
                if row['status']!='fechada':raise FalhaComissao('Origem nao fechada')
                intent,dec=self._intencao(t,tipo,f"{entidade.id}:{i['id']}")
                if dec is not None:
                    self._validar_decisao(t,tipo,dec,row['barbeiro_id'])
                    if intent['produto_id']!=row.get('produto_id') or intent['servico_id']!=row.get('servico_id'):
                        raise FalhaComissao('Item alterado apos acordo')
                esc={'barbeiro_id':row['barbeiro_id']}
                if tipo==Tipo.ATENDIMENTO_PLANO:
                    esc['servico_id']=row['servico_id']
                    # Sem ciclo, o plano historico e desconhecido. Somente
                    # ausencia comprovada permite seguir pelo legado.
                    uso_id=row.get('uso_plano_id')
                    uso=None
                    if uso_id is not None:
                        uso=self.q("""SELECT u.id,c.plano_id FROM public.usos_planos u JOIN public.plano_ciclos_clientes c
                           ON c.id=u.plano_ciclo_id AND c.assinatura_id=u.assinatura_id AND c.barbearia_id=:t
                           WHERE u.id=:id AND u.item_comanda_id=:i AND u.comanda_id=:r AND u.servico_id=:s FOR UPDATE OF c FOR SHARE OF u""",
                           t=t,id=identificador(uso_id),i=i['id'],r=entidade.id,s=row['servico_id']).mappings().one_or_none()
                    if uso is not None:esc['plano_id']=uso['plano_id']
                    if uso is None or dec is None or not dec.remunerar:
                        if self._sem_regra(t,tipo,esc):
                            omitidos.append((tipo,i['id']));continue
                        if uso is None:raise FalhaComissao('Ciclo confirmado necessario para regra possivel')
                        if dec is None:raise FalhaComissao('Atribuicao obrigatoria para regra possivel')
                    try:
                        e=self._evento(t,tipo,uso['id'],dec.referencia_servico,1,dec,esc)
                    except RegraAusente:
                        omitidos.append((tipo,i['id']));continue
                else:
                    esc['produto_id']=row['produto_id']
                    if dec is None:
                        if self._sem_regra(t,tipo,esc):
                            omitidos.append((tipo,i['id']));continue
                        if row['barbeiro_id'] is not None:
                            raise FalhaComissao('Atribuicao obrigatoria para produto com regra aplicavel')
                        # Venda da propria loja: a origem bloqueada confirma que
                        # nao existe vendedor profissional. Nao inventar intencao,
                        # beneficiario ou regra: lacrar evento sem comissao.
                        dec=Decisao(False,None,())
                        evid.setdefault('produtos_loja_sem_profissional',[]).append(i['id'])
                    try:
                        e=self._evento(t,tipo,i['id'],dinheiro(row['subtotal']),row['quantidade'],dec,esc)
                    except RegraAusente:
                        omitidos.append((tipo,i['id']));continue
                eventos.append(e)
                if intent is not None:evid['intencoes'].append(intent['id'])
        else:raise FalhaComissao('Origem invalida')
        return Lote(t,origem,entidade.id,tuple(eventos),canon(evid),tuple(omitidos))
