"""Politica candidata: sem inferir vendedor, sem selecionar regra ambigua."""
from dataclasses import dataclass
from decimal import Decimal
from .com08_motor import Modo, Regra, Participacao
from .contrato_com10 import identificador,monetario
from .com11_transacional import FalhaComissao

ESCOPO=('produto_id','plano_id','servico_id','barbeiro_id','tipo_venda_plano')

@dataclass(frozen=True)
class Decisao:
    remunerar: bool
    principal: int | None
    rateio: tuple[Participacao,...]
    referencia_servico: Decimal | None = None
    natureza: str | None = None

    def __post_init__(self):
        if not isinstance(self.rateio,tuple) or any(not isinstance(p,Participacao) for p in self.rateio):
            raise FalhaComissao('Rateio invalido')
        if type(self.remunerar) is not bool:
            raise FalhaComissao('Decisao explicita obrigatoria')
        if not self.remunerar:
            if self.principal is not None or self.rateio:
                raise FalhaComissao('Sem comissao nao admite beneficiarios')
        else:
            identificador(self.principal)
            ids=[identificador(p.profissional_id) for p in self.rateio]
            if len(set(ids))!=len(ids) or self.principal not in ids or sum(p.fracao_percentual for p in self.rateio)!=100:
                raise FalhaComissao('Rateio deve incluir principal e somar 100%')
        if self.referencia_servico is not None:
            v=monetario(self.referencia_servico)
            if v<0:raise FalhaComissao('Referencia negativa')
            object.__setattr__(self,'referencia_servico',v)
        if self.natureza is not None and self.natureza not in ('CONTRATACAO','RENOVACAO'):
            raise FalhaComissao('Natureza invalida')

    def json(self):
        return {'remunerar':self.remunerar,'principal':self.principal,
                'rateio':[{'profissional_id':p.profissional_id,'fracao_percentual':str(p.fracao_percentual)} for p in sorted(self.rateio,key=lambda p:p.profissional_id)],
                'referencia_servico':str(self.referencia_servico) if self.referencia_servico is not None else None,
                'natureza':self.natureza}

    @classmethod
    def ler(cls,doc):
        if not isinstance(doc,dict) or set(doc)!={'remunerar','principal','rateio','referencia_servico','natureza'}:
            raise FalhaComissao('Decisao desconhecida')
        return cls(doc['remunerar'],doc['principal'],tuple(Participacao(**p) for p in doc['rateio']),doc['referencia_servico'],doc['natureza'])

class RegraAusente(FalhaComissao):
    # Somente ausencia comprovada; nunca capturar conflito ou falha de infraestrutura.
    pass


def regras_possiveis(rows, contexto):
    # Campos ausentes representam dados ainda desconhecidos (ex.: vendedor).
    # None presente representa escopo conhecido sem profissional.
    return [row for row in rows if all(
        row[k] is None or k not in contexto or row[k] == contexto[k]
        for k in ESCOPO
    )]


def escolher_regra(rows, contexto):
    """Escolhe regra cujo escopo especificado domina todos os outros.
    Combinacoes incomparaveis ou duplicadas falham, nunca escolha arbitraria.
    """
    candidatos=[]
    for row in rows:
        if all(row[k] is None or row[k]==contexto.get(k) for k in ESCOPO):
            candidatos.append((row,frozenset(k for k in ESCOPO if row[k] is not None)))
    maximos=[r for r,scope in candidatos if not any(scope<other for _,other in candidatos)]
    if not maximos:
        raise RegraAusente('Nenhuma regra vigente aplicavel')
    if len(maximos)!=1:
        raise FalhaComissao('Regra ambigua; revisar acordo comercial')
    row=maximos[0]
    if row['modo']=='COTA_CICLO':
        raise FalhaComissao('Cota permanece desativada')
    return row['id'],Regra(Modo(row['modo']),Decimal(row['valor']))
