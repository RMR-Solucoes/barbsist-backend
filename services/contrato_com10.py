"""Contrato offline de escrita futura. Nao abre conexao nem persiste dados."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum


class Tipo(str, Enum):
    PRODUTO_COMANDA = 'PRODUTO_COMANDA'
    PRODUTO_VENDA = 'PRODUTO_VENDA'
    VENDA_PLANO = 'VENDA_PLANO'
    ATENDIMENTO_PLANO = 'ATENDIMENTO_PLANO'
    COTA_CICLO = 'COTA_CICLO'


def identificador(valor):
    if type(valor) is not int or valor <= 0:
        raise ValueError('Identificador positivo inteiro obrigatorio')
    return valor


def monetario(valor):
    if isinstance(valor, (bool, float)):
        raise ValueError('Usar Decimal, string ou inteiro')
    try:
        n = Decimal(valor)
        if not n.is_finite() or abs(n) > Decimal('999999999999.99'):
            raise ValueError('Valor monetario fora do limite')
        if n != n.quantize(Decimal('0.01')):
            raise ValueError('Valor deve estar em centavos')
        return n.quantize(Decimal('0.01'))
    except (InvalidOperation, TypeError) as e:
        raise ValueError('Valor monetario invalido') from e


@dataclass(frozen=True)
class Atribuicao:
    tenant: int
    origem_venda: int
    barbeiro: int | None
    tenant_barbeiro: int | None

    def __post_init__(self):
        identificador(self.tenant)
        if type(self.origem_venda) is not int or self.origem_venda not in (0, 1):
            raise ValueError('Origem deve ser 0 (loja) ou 1 (barbeiro)')
        if self.origem_venda == 0:
            if self.barbeiro is not None or self.tenant_barbeiro is not None:
                raise ValueError('Venda da loja nao atribui barbeiro')
        else:
            identificador(self.barbeiro)
            identificador(self.tenant_barbeiro)
            if self.tenant_barbeiro != self.tenant:
                raise ValueError('Barbeiro de outro tenant')


@dataclass(frozen=True)
class Fato:
    tenant: int
    tenant_origem: int
    tipo: Tipo
    origem_id: int
    barbeiro_id: int
    tenant_barbeiro: int
    regra_id: int
    tenant_regra: int
    valor: Decimal
    confirmado: bool

    def __post_init__(self):
        for n in (self.tenant, self.tenant_origem, self.origem_id,
                  self.barbeiro_id, self.tenant_barbeiro, self.regra_id, self.tenant_regra):
            identificador(n)
        if not isinstance(self.tipo, Tipo):
            raise ValueError('Tipo invalido')
        if len({self.tenant, self.tenant_origem, self.tenant_barbeiro, self.tenant_regra}) != 1:
            raise ValueError('Vinculo entre tenants proibido')
        if self.confirmado is not True:
            raise ValueError('Fato ainda nao confirmado')
        valor = monetario(self.valor)
        if valor <= 0:
            raise ValueError('Somente comissao positiva gera credito')
        object.__setattr__(self, 'valor', valor)

    @property
    def chave(self):
        # A versao da regra nao integra a identidade financeira.
        return self.tenant, self.tipo, self.origem_id, self.barbeiro_id


def validar_lote(fatos):
    vistos = set()
    for fato in fatos:
        if fato.chave in vistos:
            raise ValueError('Credito duplicado')
        vistos.add(fato.chave)


def validar_cota(fatos, *, tenant, ciclo_id, cota):
    identificador(tenant)
    identificador(ciclo_id)
    limite = monetario(cota)
    if limite < 0:
        raise ValueError('Cota negativa')
    fatos = tuple(fatos)
    validar_lote(fatos)
    if any(f.tenant != tenant or f.tipo != Tipo.COTA_CICLO or f.origem_id != ciclo_id for f in fatos):
        raise ValueError('Cota mistura tenant, ciclo ou modalidade')
    total = sum((f.valor for f in fatos), Decimal('0.00'))
    if total > limite or (fatos and total != limite):
        raise ValueError('Rateio final deve coincidir com cota')
    return total


def valor_estorno(fato, *, tenant, ja_estornado):
    identificador(tenant)
    if fato.tenant != tenant or ja_estornado is not False:
        raise ValueError('Estorno duplicado ou de outro tenant')
    return -fato.valor
