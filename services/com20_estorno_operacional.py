"""Escritor interno de reversao V2, exclusivamente chamado por devolucao operacional."""
from dataclasses import dataclass
from decimal import Decimal
import os
import re
from sqlalchemy import text
from .com11_transacional import FalhaComissao
from .com12_repositorio import RepositorioPostgreSQL, canon
from .contrato_com10 import identificador, monetario

from .com20_devolucao_permissoes import exigir_autorizacao

@dataclass(frozen=True)
class ResultadoEstorno:
    lacre_id: int
    estado: str
    ids: tuple[int,...]
    total: Decimal

def estornar_lacre_operacional(db, *, tenant, origem, origem_id, usuario_id, motivo, referencia):
    if not db.in_transaction():
        raise FalhaComissao('Estorno restrito a transacao operacional')
    # SAVEPOINT stays inside the caller's transaction; on any exception
    # no partial ledger adjustment may survive, even if caller catches it.
    with db.begin_nested():
        return _estornar(db,tenant=tenant,origem=origem,origem_id=origem_id,
                         usuario_id=usuario_id,motivo=motivo,referencia=referencia)

def _estornar(db, *, tenant, origem, origem_id, usuario_id, motivo, referencia):
    if not db.in_nested_transaction():
        raise FalhaComissao('Estorno restrito a transacao operacional')
    if db.get_bind().dialect.name != 'postgresql':
        raise FalhaComissao('PostgreSQL obrigatorio')
    def q(sql, **p):
        return db.execute(text(sql),p)
    exigir_autorizacao(db,tenant,origem,origem_id)
    tabela={'VENDA':'vendas','COMANDA':'comandas'}.get(origem)
    if tabela is None or q(f"SELECT status FROM public.{tabela} WHERE id=:r AND barbearia_id=:t FOR UPDATE",r=origem_id,t=tenant).scalar_one_or_none()!='estornada':
        raise FalhaComissao('Operacao ainda nao registrada para estorno')
    for n in (tenant,origem_id,usuario_id):
        identificador(n)
    if origem not in ('VENDA','COMANDA'):
        raise FalhaComissao('Origem nao suportada')
    if not isinstance(motivo,str) or not motivo.strip() or len(motivo)>500 or motivo!=motivo.strip():
        raise FalhaComissao('Motivo obrigatorio e limitado')
    if not isinstance(referencia,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{4,93}',referencia) or referencia.upper().startswith('LAB-'):
        raise FalhaComissao('Referencia operacional obrigatoria')
    user=q("""SELECT id FROM public.usuarios WHERE id=:u AND barbearia_id=:t
        AND ativo IS TRUE AND perfil IN ('admin','gerente') FOR SHARE""",u=usuario_id,t=tenant).scalar_one_or_none()
    if user is None:
        raise FalhaComissao('Usuario administrativo fora do tenant ou inativo')
    # Shared lock order for all callers: verified immutable seal, then all
    # original credits (ascending PK). READ COMMITTED sees concurrent replay.
    def forbidden(*a,**k):
        raise AssertionError('Estorno nao recalcula regras')
    repo=RepositorioPostgreSQL(db,forbidden,fuso_competencia=os.environ['BARBSIST_COM12_FUSO_COMPETENCIA'].strip())
    original=repo.buscar_lacre(db,(tenant,origem,origem_id))
    if original is None:
        raise FalhaComissao('Lacre original inexistente')
    lote,fatos=original
    selo=q("""SELECT id,fingerprint,qtd_creditos,total_creditos
       FROM public.comissoes_lacres_v2 WHERE barbearia_id=:t
       AND tipo_origem=:o AND origem_id=:r FOR UPDATE""",t=tenant,o=origem,r=origem_id).mappings().one()
    lid=selo['id']
    credits=q("""SELECT id,barbeiro_id,regra_id,origem,base_calculo,valor_comissao,competencia
       FROM public.comissoes_lancamentos_v2 WHERE barbearia_id=:t AND lacre_id=:l
       AND estorno_de_id IS NULL ORDER BY id FOR UPDATE""",t=tenant,l=lid).mappings().all()
    if len(credits)!=len(fatos) or len(credits)!=selo['qtd_creditos'] or sum((c['valor_comissao'] for c in credits),Decimal('0.00'))!=selo['total_creditos']:
        raise FalhaComissao('Creditos originais divergentes')
    if not credits:
        return ResultadoEstorno(lid,'SEM_CREDITOS',(),Decimal('0.00'))
    def evidence(c):
        return {'versao':1,'laboratorio':False,'referencia_operacional':referencia,
                'lacre_original_id':lid,'fingerprint_original':selo['fingerprint'],
                'tipo_origem':origem,'origem_id':origem_id,
                'competencia_original':c['competencia'].isoformat()}
    def existing():
        return q("""SELECT e.id,e.estorno_de_id,e.barbeiro_id,e.regra_id,e.origem,
                    e.base_calculo,e.valor_comissao,e.usuario_id,e.motivo,e.evidencia
            FROM public.comissoes_lancamentos_v2 e
            JOIN public.comissoes_lancamentos_v2 c ON c.id=e.estorno_de_id AND c.barbearia_id=e.barbearia_id
            WHERE c.barbearia_id=:t AND c.lacre_id=:l ORDER BY c.id""",t=tenant,l=lid).mappings().all()
    def verify(rows):
        if len(rows)!=len(credits):
            raise FalhaComissao('Estorno parcial preexistente; conciliacao obrigatoria')
        for c,e in zip(credits,rows):
            if (e['estorno_de_id'],e['barbeiro_id'],e['regra_id'],e['origem'],e['base_calculo'],
                e['valor_comissao'],e['usuario_id'],e['motivo'],e['evidencia']) != (
                c['id'],c['barbeiro_id'],c['regra_id'],c['origem'],c['base_calculo'],
                -c['valor_comissao'],usuario_id,motivo,evidence(c)):
                raise FalhaComissao('Reprocessamento de estorno divergente')
        return tuple(e['id'] for e in rows)
    already=existing()
    value=monetario(-selo['total_creditos'])
    if already:
        return ResultadoEstorno(lid,'REPROCESSADO',verify(already),value)
    # Only the historical credits supply amounts, rule, base and recipient.
    # Reversal is posted in its current competence, not backdated.
    for c in credits:
        q("""INSERT INTO public.comissoes_lancamentos_v2
             (barbearia_id,barbeiro_id,regra_id,origem,estorno_de_id,base_calculo,
              valor_comissao,evidencia,competencia,ocorrido_em,usuario_id,motivo)
             SELECT barbearia_id,barbeiro_id,regra_id,origem,id,base_calculo,
              -valor_comissao,CAST(:ev AS jsonb),
              date_trunc('month',timezone(:fuso,transaction_timestamp()))::date,
              transaction_timestamp(),:u,:m
             FROM public.comissoes_lancamentos_v2
             WHERE barbearia_id=:t AND id=:id AND lacre_id=:l AND estorno_de_id IS NULL""",
          fuso=os.environ['BARBSIST_COM12_FUSO_COMPETENCIA'].strip(),ev=canon(evidence(c)),u=usuario_id,m=motivo,t=tenant,id=c['id'],l=lid)
    ids=verify(existing())
    if repo.buscar_lacre(db,(tenant,origem,origem_id))!=(lote,fatos):
        raise FalhaComissao('Historico original alterado')
    return ResultadoEstorno(lid,'CRIADO',ids,value)
