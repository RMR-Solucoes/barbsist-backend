"""COM11-B: integracao candidata; sem ORM nem repositorio real.

A porta recebe exclusivamente um repositorio interno, vinculado a MESMA sessao.
Nenhum commit/rollback e feito aqui. A transacao e responsabilidade do chamador.
O repositorio e o lacre de apuracao exigem implementacao/migracao homologada.
"""
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from .com08_motor import Evento, TipoOrigem, Modo, Regra, Participacao, calcular, dinheiro
from .contrato_com10 import Tipo, Fato, Atribuicao, identificador, monetario, validar_lote

FLAG = 'barbsist_com11_candidata'
PORTA = 'barbsist_com11_porta'


class FalhaComissao(RuntimeError):
    """Nao usar HTTP 409: webhook pode interpreta-lo como pagamento duplicado."""


@dataclass(frozen=True)
class EventoValidado:
    tenant: int
    tipo: Tipo
    origem_id: int  # PK legada: item, pagamento ou uso; nunca chave de regra
    base_total: Decimal
    quantidade: int
    regra_id: int | None
    tenant_regra: int | None
    regra: Regra
    participantes: tuple[Participacao, ...]
    tenants_participantes: tuple[tuple[int, int], ...]
    atribuicao: Atribuicao | None = None
    # Deve ser fornecido pelo repositorio apos conferencias transacionais.
    confirmado: bool = False

    def __post_init__(self):
        identificador(self.tenant); identificador(self.origem_id)
        if self.confirmado is not True:
            raise FalhaComissao('Fato sem confirmacao validada')
        if not isinstance(self.tipo, Tipo) or self.tipo == Tipo.COTA_CICLO:
            raise FalhaComissao('Tipo direto invalido; cota nao e credito por uso')
        base = monetario(self.base_total)
        if base < 0 or type(self.quantidade) is not int or self.quantidade <= 0:
            raise FalhaComissao('Base ou quantidade invalida')
        if self.tipo in (Tipo.VENDA_PLANO, Tipo.ATENDIMENTO_PLANO) and self.quantidade != 1:
            raise FalhaComissao('Plano exige quantidade um')
        object.__setattr__(self, 'base_total', base)
        if not isinstance(self.regra, Regra) or not isinstance(self.regra.modo, Modo):
            raise FalhaComissao('Regra invalida')
        ids = tuple(p.profissional_id for p in self.participantes)
        for pid, tenant in self.tenants_participantes:
            identificador(pid); identificador(tenant)
        if len(set(ids)) != len(ids) or len(set(self.tenants_participantes)) != len(self.tenants_participantes):
            raise FalhaComissao('Beneficiario repetido')
        if set(self.tenants_participantes) != {(p, self.tenant) for p in ids}:
            raise FalhaComissao('Beneficiarios invalidos ou de outro tenant')
        for pid in ids: identificador(pid)
        if self.regra.modo == Modo.SEM_COMISSAO:
            if ids or self.regra.valor != 0:
                raise FalhaComissao('Regra sem comissao nao gera parcelas')
            if (self.regra_id is None) != (self.tenant_regra is None):
                raise FalhaComissao('Regra incompleta')
        else:
            if not ids:
                raise FalhaComissao('Regra remunerada exige beneficiario')
            identificador(self.regra_id)
            if self.tenant_regra != self.tenant:
                raise FalhaComissao('Regra de outro tenant')
        if self.regra_id is not None:
            identificador(self.regra_id)
            if self.tenant_regra != self.tenant:
                raise FalhaComissao('Regra de outro tenant')
        if self.tipo != Tipo.ATENDIMENTO_PLANO:
            if not isinstance(self.atribuicao, Atribuicao) or self.atribuicao.tenant != self.tenant:
                raise FalhaComissao('Atribuicao comercial ausente ou invalida')
            if self.atribuicao.origem_venda == 0 and self.regra.modo != Modo.SEM_COMISSAO:
                raise FalhaComissao('Venda da loja nao remunera barbeiro')
            if ids and self.atribuicao.barbeiro not in ids:
                raise FalhaComissao('Barbeiro atribuido ausente do rateio')
        elif self.atribuicao is not None:
            raise FalhaComissao('Atendimento nao usa atribuicao de venda')

    @property
    def chave(self):
        return (self.tenant, self.tipo.value, self.origem_id)

    def parcelas(self):
        # Percentual sobre o subtotal confirmado, sem dividir e arredondar
        # por unidade. Fixo por unidade usa a quantidade original.
        tipo = {Tipo.PRODUTO_COMANDA: TipoOrigem.PRODUTO, Tipo.PRODUTO_VENDA: TipoOrigem.PRODUTO,
                Tipo.VENDA_PLANO: TipoOrigem.VENDA_PLANO,
                Tipo.ATENDIMENTO_PLANO: TipoOrigem.ATENDIMENTO_PLANO}[self.tipo]
        qtd = self.quantidade if self.regra.modo == Modo.FIXO_UNIDADE else 1
        evento = Evento(self.tenant,tipo,self.origem_id,self.origem_id,qtd,self.base_total,
                        self.regra,self.participantes)
        return tuple(Fato(self.tenant,self.tenant,self.tipo,self.origem_id,p.profissional_id,
                          self.tenant,self.regra_id,self.tenant,p.valor,True) for p in calcular(evento))


@dataclass(frozen=True)
class Lote:
    tenant: int
    origem: str
    origem_id: int
    eventos: tuple[EventoValidado, ...]
    # Identidade canonica do snapshot comercial/financeiro validado.
    evidencia: str
    # Identidade fisica do item (inclusive atendimento), ou pagamento.
    sem_regra: tuple[tuple[Tipo,int], ...] = ()

    def __post_init__(self):
        identificador(self.tenant); identificador(self.origem_id)
        if self.origem not in ('COMANDA','VENDA','PAGAMENTO_PLANO'):
            raise FalhaComissao('Origem de lote invalida')
        if not isinstance(self.evidencia,str) or not self.evidencia.strip():
            raise FalhaComissao('Evidencia do lote obrigatoria')
        allowed = {'COMANDA':{Tipo.PRODUTO_COMANDA,Tipo.ATENDIMENTO_PLANO},
                   'VENDA':{Tipo.PRODUTO_VENDA},'PAGAMENTO_PLANO':{Tipo.VENDA_PLANO}}[self.origem]
        if len({e.chave for e in self.eventos}) != len(self.eventos):
            raise FalhaComissao('Fato duplicado no lote')
        if any(e.tenant != self.tenant or e.tipo not in allowed for e in self.eventos):
            raise FalhaComissao('Evento incompativel com lote')
        if type(self.sem_regra) is not tuple or any(type(x) is not tuple or len(x)!=2 or not isinstance(x[0],Tipo) or x[0] not in allowed or type(x[1]) is not int or x[1]<=0 for x in self.sem_regra):
            raise FalhaComissao('Exclusao sem regra invalida')
        if len(set(self.sem_regra))!=len(self.sem_regra):raise FalhaComissao('Exclusao repetida')
        if self.origem == 'PAGAMENTO_PLANO' and any(i!=self.origem_id for _,i in self.sem_regra):raise FalhaComissao('Exclusao de pagamento divergente')
        if self.origem == 'PAGAMENTO_PLANO' and any(e.origem_id != self.origem_id for e in self.eventos):
            raise FalhaComissao('Pagamento divergente')

    @property
    def chave(self):
        return (self.tenant,self.origem,self.origem_id)

    def fatos(self):
        fatos = tuple(f for e in self.eventos for f in e.parcelas())
        validar_lote(fatos)
        return fatos


class Repositorio(Protocol):
    # Implementacoes futuras devem carregar dados autenticados, travar origem,
    # regra, ciclo e vinculos; jamais construir lote de campos nao confiaveis.
    # Deve usar somente a sessao recebida, sem commit e sem chamada externa.
    def construir_lote_bloqueado(self, db, origem, entidade, itens, contexto) -> Lote: ...
    # Lacre por lote INCLUSIVE zero, persistido na mesma transacao. COM10 nao
    # possui lacre suficiente no desenho atual; falta migracao revisada.
    def buscar_lacre(self, db, chave): ...
    def gravar_lote_e_lacre(self, db, lote, fatos): ...


class PortaTransacional:
    def __init__(self, db, repositorio):
        self.db = db
        self.repositorio = repositorio
        self.ultimo_lote = None

    def registrar(self, origem, entidade, itens, contexto, esperado_tenant):
        identificador(esperado_tenant)
        eid = identificador(entidade.id)
        if origem in ('COMANDA','VENDA'):
            if entidade.barbearia_id != esperado_tenant or entidade.status != 'fechada':
                raise FalhaComissao('Origem nao fechada ou de outro tenant')
        elif origem == 'PAGAMENTO_PLANO':
            if entidade.status != 'PAGO':
                raise FalhaComissao('Pagamento nao confirmado')
        else:
            raise FalhaComissao('Origem invalida')
        if origem == 'COMANDA':
            esperados = {(Tipo.PRODUTO_COMANDA,i.id) for i in itens if i.tipo=='produto'}
            usos = [i for i in itens if i.tipo=='servico' and i.pago_com_plano is True]
            esperados |= {(Tipo.ATENDIMENTO_PLANO,i.id) for i in usos}
            if len(esperados)!=sum(i.tipo=='produto' for i in itens)+len(usos):
                raise FalhaComissao('Itens ou usos repetidos')
        elif origem == 'VENDA':
            usos=[]
            esperados = {(Tipo.PRODUTO_VENDA,i.id) for i in itens}
            if len(esperados) != len(itens):raise FalhaComissao('Itens repetidos')
        else:
            usos=[]
            esperados = {(Tipo.VENDA_PLANO,eid)}
        lote = self.repositorio.construir_lote_bloqueado(self.db,origem,entidade,itens,contexto)
        if not isinstance(lote,Lote) or lote.chave != (esperado_tenant,origem,eid):
            raise FalhaComissao('Lote de outra origem/tenant')
        cobertos=set()
        for e in lote.eventos:
            if e.tipo==Tipo.ATENDIMENTO_PLANO:
                itens_uso=[i.id for i in usos if i.uso_plano_id==e.origem_id]
                if len(itens_uso)!=1:raise FalhaComissao('Uso duplicado ou inexistente')
                chave=(e.tipo,itens_uso[0])
            else:chave=(e.tipo,e.origem_id)
            if chave in cobertos:raise FalhaComissao('Item duplicado')
            cobertos.add(chave)
        excluidos=set(lote.sem_regra)
        if cobertos & excluidos or cobertos | excluidos != esperados:
            raise FalhaComissao('Lote omite ou acrescenta fatos da origem')
        # Conferir a base real do registro principal, nao confiar so no
        # retorno do repositorio. Floats legados sao normalizados em centavos.
        por_id = {i.id:i for i in itens}
        for evento in lote.eventos:
            if evento.tipo in (Tipo.PRODUTO_COMANDA,Tipo.PRODUTO_VENDA):
                item = por_id[evento.origem_id]
                if (evento.quantidade != item.quantidade
                    or evento.base_total != dinheiro(item.subtotal)):
                    raise FalhaComissao('Base ou quantidade diverge do item confirmado')
                if evento.atribuicao.origem_venda == 1 and evento.atribuicao.barbeiro != entidade.barbeiro_id:
                    raise FalhaComissao('Vendedor diverge do barbeiro da origem')
            elif evento.tipo == Tipo.VENDA_PLANO:
                if evento.base_total != dinheiro(entidade.valor):
                    raise FalhaComissao('Base diverge do pagamento confirmado')
            elif evento.tipo == Tipo.ATENDIMENTO_PLANO and evento.participantes:
                if entidade.barbeiro_id not in {p.profissional_id for p in evento.participantes}:
                    raise FalhaComissao('Executor ausente no rateio do atendimento')
        fatos = lote.fatos()
        # Reprocessamento deve ser exatamente equivalente, nao apenas mesma chave.
        anterior = self.repositorio.buscar_lacre(self.db,lote.chave)
        if anterior is not None:
            if anterior != (lote,fatos):
                raise FalhaComissao('Reprocessamento divergente; conciliacao obrigatoria')
            self.ultimo_lote = lote
            return fatos
        self.repositorio.gravar_lote_e_lacre(self.db,lote,fatos)
        self.ultimo_lote = lote
        return fatos


def solicitado(db):
    return getattr(db,'info',{}).get(FLAG) is True


def porta_atual(db):
    info = getattr(db,'info',{})
    if not solicitado(db):
        return None
    porta = info.get(PORTA)
    if not isinstance(porta,PortaTransacional) or porta.db is not db:
        raise FalhaComissao('COM11 solicitada sem porta vinculada a sessao')
    return porta


def ativo(db):
    return porta_atual(db) is not None


def registrar(db, origem, entidade, itens=(), contexto=None, tenant=None):
    porta = porta_atual(db)
    if porta is None:
        return ()
    try:
        fatos = porta.registrar(origem,entidade,tuple(itens),contexto,tenant)
        # Forcar integridade da escrita dentro da guarda de erro, antes do
        # tratamento de IntegrityError do fluxo legado de pagamento.
        db.flush()
        return fatos
    except Exception as exc:
        # Inclui IntegrityError de repositorio: nao permitir classificacao
        # automatica como duplicidade de pagamento em plano_service/webhook.
        raise FalhaComissao('Falha na apuracao COM11; reverter transacao') from exc


def itens_avulsos(db,itens):
    porta=porta_atual(db)
    if porta is None:return itens
    if porta.ultimo_lote is None or porta.ultimo_lote.origem!='COMANDA':
        raise FalhaComissao('Apuracao V2 deve preceder filtro legado')
    cobertos={e.origem_id for e in porta.ultimo_lote.eventos if e.tipo==Tipo.ATENDIMENTO_PLANO}
    return [i for i in itens if not (i.tipo=='servico' and i.pago_com_plano is True and i.uso_plano_id in cobertos)]
