"""COM-08 — motor puro de cálculo de comissões. Sem I/O, SQL, API ou efeitos laterais.

Candidato isolado: não é substituto direto dos serviços do BarbSist sem adaptação.
Valores em BRL, com Decimal; arredondamento HALF_UP em centavos.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from typing import Iterable

CENT = Decimal('0.01')
HUNDRED = Decimal('100')


class ErroComissao(ValueError):
    pass


class TipoOrigem(str, Enum):
    PRODUTO = 'PRODUTO'
    VENDA_PLANO = 'VENDA_PLANO'
    ATENDIMENTO_PLANO = 'ATENDIMENTO_PLANO'


class Modo(str, Enum):
    SEM_COMISSAO = 'SEM_COMISSAO'
    PERCENTUAL = 'PERCENTUAL'
    FIXO_UNIDADE = 'FIXO_UNIDADE'
    FIXO_EVENTO = 'FIXO_EVENTO'


def dinheiro(valor: Decimal | str | int) -> Decimal:
    try:
        d = Decimal(str(valor))
    except Exception as e:
        raise ErroComissao('Valor monetário inválido') from e
    if not d.is_finite():
        raise ErroComissao('Valor não finito')
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Regra:
    modo: Modo
    valor: Decimal = Decimal('0')

    def __post_init__(self):
        v = Decimal(str(self.valor))
        if not v.is_finite() or v < 0:
            raise ErroComissao('Regra negativa ou não finita')
        if self.modo == Modo.PERCENTUAL and v > HUNDRED:
            raise ErroComissao('Percentual acima de 100')
        if self.modo == Modo.SEM_COMISSAO and v != 0:
            raise ErroComissao('SEM_COMISSAO deve ter valor zero')
        object.__setattr__(self, 'valor', v)


@dataclass(frozen=True)
class Participacao:
    profissional_id: int
    fracao_percentual: Decimal

    def __post_init__(self):
        p = Decimal(str(self.fracao_percentual))
        if self.profissional_id <= 0 or not p.is_finite() or p <= 0 or p > 100:
            raise ErroComissao('Participação inválida')
        object.__setattr__(self, 'fracao_percentual', p)


@dataclass(frozen=True)
class Evento:
    barbearia_id: int
    origem_tipo: TipoOrigem
    origem_id: int
    item_id: int
    quantidade: int
    base_unitaria: Decimal
    regra: Regra
    participacoes: tuple[Participacao, ...]
    versao: int = 1
    # Identidade da ocorrência dentro de uma origem, para não colidir itens repetidos.
    ocorrencia: str = 'principal'

    def __post_init__(self):
        if self.barbearia_id <= 0 or self.origem_id <= 0 or self.item_id <= 0 or self.versao <= 0:
            raise ErroComissao('IDs/versão inválidos')
        if not self.ocorrencia or '|' in self.ocorrencia:
            raise ErroComissao('Ocorrência inválida')
        if type(self.quantidade) is not int or self.quantidade <= 0:
            raise ErroComissao('Quantidade inválida')
        base = dinheiro(self.base_unitaria)
        if base < 0:
            raise ErroComissao('Base negativa')
        object.__setattr__(self, 'base_unitaria', base)
        ids = [p.profissional_id for p in self.participacoes]
        if len(ids) != len(set(ids)):
            raise ErroComissao('Profissional duplicado')
        total = sum((p.fracao_percentual for p in self.participacoes), Decimal('0'))
        if self.regra.modo == Modo.SEM_COMISSAO:
            if self.participacoes:
                raise ErroComissao('SEM_COMISSAO não admite participantes')
        elif total != 100:
            raise ErroComissao('Participações devem somar 100%')
        if self.origem_tipo != TipoOrigem.PRODUTO and self.quantidade != 1:
            raise ErroComissao('Plano exige quantidade 1 por evento')
        if self.origem_tipo != TipoOrigem.PRODUTO and self.regra.modo == Modo.FIXO_UNIDADE:
            raise ErroComissao('FIXO_UNIDADE reservado a produtos')

    @property
    def chave(self) -> str:
        return f'{self.barbearia_id}|{self.origem_tipo.value}|{self.origem_id}|{self.item_id}|{self.ocorrencia}|{self.versao}'


@dataclass(frozen=True)
class Lancamento:
    chave_evento: str
    profissional_id: int
    valor: Decimal


def total_comissao(e: Evento) -> Decimal:
    if e.regra.modo == Modo.SEM_COMISSAO:
        return Decimal('0.00')
    if e.regra.modo == Modo.PERCENTUAL:
        return dinheiro(e.base_unitaria * e.quantidade * e.regra.valor / HUNDRED)
    if e.regra.modo == Modo.FIXO_UNIDADE:
        return dinheiro(e.regra.valor * e.quantidade)
    if e.regra.modo == Modo.FIXO_EVENTO:
        return dinheiro(e.regra.valor)
    raise ErroComissao('Modo desconhecido')


def calcular(e: Evento) -> tuple[Lancamento, ...]:
    """Aloca centavos por maiores restos; desempate por profissional_id.

    Regra de negócio: valores não podem ser maiores que o total disponível
    por efeito de arredondamentos. A participação é fração da comissão,
    não multiplicação de comissões independentes.
    """
    total = total_comissao(e)
    if total == 0:
        return ()
    centavos = int(total / CENT)
    pesos = [(p.profissional_id, p.fracao_percentual) for p in e.participacoes]
    pisos = {pid: int(Decimal(centavos) * pct / HUNDRED) for pid, pct in pesos}
    sobras = centavos - sum(pisos.values())
    ranking = sorted(pesos, key=lambda x: (-(Decimal(centavos) * x[1] / HUNDRED - pisos[x[0]]), x[0]))
    for pid, _ in ranking[:sobras]:
        pisos[pid] += 1
    return tuple(Lancamento(e.chave, pid, CENT * pisos[pid]) for pid in sorted(pisos) if pisos[pid] > 0)


def chave_estorno(chave_original: str) -> str:
    if not chave_original:
        raise ErroComissao('Chave original obrigatória')
    return 'ESTORNO|' + chave_original


def estornar(lancamentos: Iterable[Lancamento]) -> tuple[Lancamento, ...]:
    dados = tuple(lancamentos)
    return tuple(Lancamento(chave_estorno(l.chave_evento), l.profissional_id, -l.valor) for l in dados)


def verificar_cota(mensal_limite: int | None, realizados: int, reservas: int = 0) -> bool:
    """Verifica elegibilidade de 1 atendimento; sem mutação da cota.

    None = ilimitado; 0 = nenhum atendimento permitido. O sistema chamador
    deve bloquear concorrência no banco antes de confirmar reserva/consumo.
    """
    if mensal_limite is not None and (type(mensal_limite) is not int or mensal_limite < 0):
        raise ErroComissao('Limite inválido')
    if type(realizados) is not int or type(reservas) is not int or min(realizados, reservas) < 0:
        raise ErroComissao('Contadores inválidos')
    return mensal_limite is None or realizados + reservas < mensal_limite
