from fastapi import (
    APIRouter,
    Depends,
    HTTPException
)

from sqlalchemy.orm import (
    Session,
    joinedload
)

import models
from services.adequacao_plano_saas_service import validar_barbeiro_liberado_por_plano

from database import get_db

from schemas import (
    ComandaCreate,
    ComandaResponse,
    AdicionarServicoComanda,
    AdicionarProdutoComanda,
    AdicionarMensalidadePlanoComanda,
    ItemComandaResponse,
    FecharComanda,
    UsarPlanoItemComandaRequest
)

from services.comanda_service import (
    fechar_comanda_service,
    obter_assinatura_disponivel_comanda_service,
    usar_plano_em_item_comanda_service,
    remover_item_comanda_service,
    cancelar_comanda_service,
    excluir_comanda_teste_service,
    validar_sem_pagamento_online_pendente,
    adicionar_mensalidade_plano_comanda_service,
)

from services.estoque_service import (
    baixar_estoque,
    obter_produto_para_movimentacao,
)

from auth.permissions import (
    admin_gerente_recepcao_ou_barbeiro,
    admin_gerente_ou_recepcao,
    admin_ou_gerente,
)

from services.mercado_pago_service import (
    cancelar_cobranca_comanda_service,
)

from auth.dependencies import (
    get_barbeiro_logado
)

from auth.tenant import (
    buscar_da_barbearia,
    consultar_da_barbearia,
    obter_barbearia_id
)


router = APIRouter(
    prefix="/comandas",
    tags=["Comandas"]
)


def _validar_acesso_barbeiro(
    usuario_logado,
    comanda,
):
    perfil = (getattr(usuario_logado, "perfil", "") or "").lower()

    if perfil != "barbeiro":
        return

    if (
        getattr(usuario_logado, "barbeiro_id", None)
        != comanda.barbeiro_id
    ):
        raise HTTPException(
            status_code=403,
            detail="O barbeiro só pode operar suas próprias comandas.",
        )

@router.post(
    "",
    response_model=ComandaResponse
)
def abrir_comanda(
    comanda: ComandaCreate,
    db: Session = Depends(get_db),
    usuario_logado=Depends(
        admin_gerente_recepcao_ou_barbeiro
    )
):
    barbearia_id = obter_barbearia_id(
        usuario_logado
    )

    perfil = (
        getattr(usuario_logado, "perfil", "") or ""
    ).lower()

    barbeiro_id = None

    if perfil == "barbeiro":
        barbeiro_usuario_id = getattr(
            usuario_logado,
            "barbeiro_id",
            None,
        )

        if barbeiro_usuario_id is None:
            raise HTTPException(
                status_code=403,
                detail=(
                    "Usuario barbeiro sem vinculo "
                    "com barbeiro."
                ),
            )

        if comanda.barbeiro_id != barbeiro_usuario_id:
            raise HTTPException(
                status_code=403,
                detail=(
                    "O barbeiro so pode abrir "
                    "comanda para si proprio."
                ),
            )

    if comanda.barbeiro_id is not None:
        barbeiro = buscar_da_barbearia(
            db=db,
            model=models.Barbeiro,
            registro_id=comanda.barbeiro_id,
            usuario=usuario_logado,
            mensagem_nao_encontrado=(
                "Barbeiro nao encontrado ou inativo."
            )
        )

        if not barbeiro.ativo:
            raise HTTPException(
                status_code=404,
                detail=(
                    "Barbeiro nao encontrado ou inativo."
                )
            )

        try:
            validar_barbeiro_liberado_por_plano(db, barbearia_id, barbeiro.id)
        except ValueError as erro:
            raise HTTPException(status_code=403, detail=str(erro))

        barbeiro_id = barbeiro.id

    cliente_id = None

    if comanda.cliente_id is not None:
        cliente = buscar_da_barbearia(
            db=db,
            model=models.Cliente,
            registro_id=comanda.cliente_id,
            usuario=usuario_logado,
            mensagem_nao_encontrado=(
                "Cliente não encontrado ou inativo."
            )
        )

        if not cliente.ativo:
            raise HTTPException(
                status_code=404,
                detail="Cliente não encontrado ou inativo."
            )

        cliente_id = cliente.id

    nova_comanda = models.Comanda(
        cliente_id=cliente_id,
        barbeiro_id=barbeiro_id,
        status="aberta",
        total=0,
        barbearia_id=barbearia_id
    )

    db.add(nova_comanda)
    db.commit()
    db.refresh(nova_comanda)

    return nova_comanda


@router.get(
    "",
    response_model=list[ComandaResponse]
)
def listar_comandas(
    db: Session = Depends(get_db),
    usuario_logado=Depends(
        admin_gerente_recepcao_ou_barbeiro
    )
):
    query = consultar_da_barbearia(
        db=db,
        model=models.Comanda,
        usuario=usuario_logado,
    )

    if (
        (getattr(usuario_logado, "perfil", "") or "").lower()
        == "barbeiro"
    ):
        barbeiro_id = getattr(
            usuario_logado,
            "barbeiro_id",
            None,
        )

        if barbeiro_id is None:
            raise HTTPException(
                status_code=403,
                detail="Usuário barbeiro sem vínculo com barbeiro.",
            )

        query = query.filter(
            models.Comanda.barbeiro_id == barbeiro_id
        )

    return (
        query
        .options(
            joinedload(models.Comanda.cliente),
            joinedload(models.Comanda.barbeiro),
            joinedload(models.Comanda.itens)
        )
        .order_by(
            models.Comanda.id.desc()
        )
        .all()
    )


@router.get(
    "/minhas",
    response_model=list[ComandaResponse]
)
def minhas_comandas(
    barbeiro_id: int = Depends(
        get_barbeiro_logado
    ),
    db: Session = Depends(get_db),
    usuario_logado=Depends(
        admin_gerente_recepcao_ou_barbeiro
    )
):
    return (
        consultar_da_barbearia(
            db=db,
            model=models.Comanda,
            usuario=usuario_logado
        )
        .options(
            joinedload(models.Comanda.cliente),
            joinedload(models.Comanda.barbeiro),
            joinedload(models.Comanda.itens)
        )
        .filter(
            models.Comanda.barbeiro_id
            == barbeiro_id
        )
        .order_by(
            models.Comanda.id.desc()
        )
        .all()
    )


@router.get(
    "/{comanda_id}",
    response_model=ComandaResponse
)
def buscar_comanda(
    comanda_id: int,
    db: Session = Depends(get_db),
    usuario_logado=Depends(
        admin_gerente_recepcao_ou_barbeiro
    )
):
    comanda = (
        consultar_da_barbearia(
            db=db,
            model=models.Comanda,
            usuario=usuario_logado
        )
        .options(
            joinedload(models.Comanda.cliente),
            joinedload(models.Comanda.barbeiro),
            joinedload(models.Comanda.itens)
        )
        .filter(
            models.Comanda.id == comanda_id
        )
        .first()
    )

    if not comanda:
        raise HTTPException(
            status_code=404,
            detail="Comanda não encontrada."
        )

    _validar_acesso_barbeiro(
        usuario_logado,
        comanda,
    )

    return comanda


@router.get(
    "/{comanda_id}/assinatura"
)
def consultar_assinatura_da_comanda(
    comanda_id: int,
    db: Session = Depends(get_db),
    usuario_logado=Depends(
        admin_gerente_recepcao_ou_barbeiro
    )
):
    comanda = buscar_da_barbearia(
        db=db,
        model=models.Comanda,
        registro_id=comanda_id,
        usuario=usuario_logado,
        mensagem_nao_encontrado="Comanda n?o encontrada."
    )

    _validar_acesso_barbeiro(
        usuario_logado,
        comanda,
    )

    return obter_assinatura_disponivel_comanda_service(
        db=db,
        comanda_id=comanda_id,
        usuario_logado=usuario_logado
    )


@router.post(
    "/{comanda_id}/servicos",
    response_model=ItemComandaResponse
)
def adicionar_servico_na_comanda(
    comanda_id: int,
    item: AdicionarServicoComanda,
    db: Session = Depends(get_db),
    usuario_logado=Depends(
        admin_gerente_recepcao_ou_barbeiro
    )
):
    if item.quantidade <= 0:
        raise HTTPException(
            status_code=400,
            detail=(
                "A quantidade do serviço deve ser "
                "maior que zero."
            )
        )

    comanda = buscar_da_barbearia(
        db=db,
        model=models.Comanda,
        registro_id=comanda_id,
        usuario=usuario_logado,
        mensagem_nao_encontrado=(
            "Comanda não encontrada ou já fechada."
        )
    )

    from services.com12_ativacao import preparar as _com12_preparar
    from services.com20_financeiro import elegivel as _com20_elegivel
    if (_com12_preparar(db, comanda.barbearia_id)
        or _com20_elegivel(comanda.barbearia_id, "COMANDA", comanda_id)):
        comanda = (
            db.query(models.Comanda)
            .filter(models.Comanda.id == comanda_id,
                    models.Comanda.barbearia_id == comanda.barbearia_id)
            .populate_existing()
            .with_for_update(of=models.Comanda)
            .one()
        )

    _validar_acesso_barbeiro(
        usuario_logado,
        comanda,
    )

    validar_sem_pagamento_online_pendente(
        db, comanda.id, comanda.barbearia_id
    )

    if comanda.status != "aberta":
        raise HTTPException(
            status_code=404,
            detail=(
                "Comanda não encontrada ou já fechada."
            )
        )

    if comanda.barbeiro_id is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "Informe um barbeiro antes de "
                "adicionar servicos a comanda."
            ),
        )

    servico = buscar_da_barbearia(
        db=db,
        model=models.Servico,
        registro_id=item.servico_id,
        usuario=usuario_logado,
        mensagem_nao_encontrado=(
            "Serviço não encontrado ou inativo."
        )
    )

    if not servico.ativo:
        raise HTTPException(
            status_code=404,
            detail="Serviço não encontrado ou inativo."
        )

    subtotal = (
        servico.preco * item.quantidade
    )

    novo_item = models.ItemComanda(
        comanda_id=comanda.id,
        tipo="servico",
        descricao=servico.nome,
        quantidade=item.quantidade,
        valor_unitario=servico.preco,
        subtotal=subtotal,
        servico_id=servico.id,
        pago_com_plano=False,
        uso_plano_id=None
    )

    comanda.total = (
        (comanda.total or 0) + subtotal
    )

    db.add(novo_item)
    db.commit()
    db.refresh(novo_item)

    return novo_item


@router.post(
    "/{comanda_id}/produtos",
    response_model=ItemComandaResponse
)
def adicionar_produto_na_comanda(
    comanda_id: int,
    item: AdicionarProdutoComanda,
    db: Session = Depends(get_db),
    usuario_logado=Depends(
        admin_gerente_recepcao_ou_barbeiro
    )
):
    if item.quantidade <= 0:
        raise HTTPException(
            status_code=400,
            detail=(
                "A quantidade do produto deve ser "
                "maior que zero."
            )
        )

    comanda = buscar_da_barbearia(
        db=db,
        model=models.Comanda,
        registro_id=comanda_id,
        usuario=usuario_logado,
        mensagem_nao_encontrado=(
            "Comanda não encontrada ou já fechada."
        )
    )

    from services.com12_ativacao import preparar as _com12_preparar
    from services.com20_financeiro import elegivel as _com20_elegivel
    if (_com12_preparar(db, comanda.barbearia_id)
        or _com20_elegivel(comanda.barbearia_id, "COMANDA", comanda_id)):
        comanda = (
            db.query(models.Comanda)
            .filter(models.Comanda.id == comanda_id,
                    models.Comanda.barbearia_id == comanda.barbearia_id)
            .populate_existing()
            .with_for_update(of=models.Comanda)
            .one()
        )

    _validar_acesso_barbeiro(
        usuario_logado,
        comanda,
    )

    validar_sem_pagamento_online_pendente(
        db, comanda.id, comanda.barbearia_id
    )

    if comanda.status != "aberta":
        raise HTTPException(
            status_code=404,
            detail=(
                "Comanda não encontrada ou já fechada."
            )
        )

    produto = obter_produto_para_movimentacao(
        db,
        produto_id=item.produto_id,
        barbearia_id=comanda.barbearia_id,
    )

    subtotal = (
        produto.preco_venda
        * item.quantidade
    )

    novo_item = models.ItemComanda(
        comanda_id=comanda.id,
        tipo="produto",
        descricao=produto.nome,
        quantidade=item.quantidade,
        valor_unitario=produto.preco_venda,
        subtotal=subtotal,
        produto_id=produto.id,
        pago_com_plano=False,
        uso_plano_id=None
    )

    baixar_estoque(
        produto=produto,
        quantidade=item.quantidade,
        db=db,
        origem="COMANDA",
        referencia_id=comanda.id,
        usuario_id=getattr(usuario_logado, "id", None),
        observacao=f"Produto adicionado à comanda #{comanda.id}.",
    )

    comanda.total = (
        (comanda.total or 0) + subtotal
    )

    db.add(novo_item)
    db.commit()
    db.refresh(novo_item)

    return novo_item


@router.post(
    "/{comanda_id}/mensalidade-plano",
    response_model=ItemComandaResponse,
)
def adicionar_mensalidade_plano_na_comanda(
    comanda_id: int,
    item: AdicionarMensalidadePlanoComanda,
    db: Session = Depends(get_db),
    usuario_logado=Depends(admin_gerente_recepcao_ou_barbeiro),
):
    return adicionar_mensalidade_plano_comanda_service(
        db=db,
        comanda_id=comanda_id,
        assinatura_id=item.assinatura_id,
        usuario_logado=usuario_logado,
    )


@router.get(
    "/{comanda_id}/itens",
    response_model=list[ItemComandaResponse]
)
def listar_itens_da_comanda(
    comanda_id: int,
    db: Session = Depends(get_db),
    usuario_logado=Depends(
        admin_gerente_recepcao_ou_barbeiro
    )
):
    comanda = buscar_da_barbearia(
        db=db,
        model=models.Comanda,
        registro_id=comanda_id,
        usuario=usuario_logado,
        mensagem_nao_encontrado=(
            "Comanda não encontrada."
        )
    )

    _validar_acesso_barbeiro(
        usuario_logado,
        comanda,
    )

    return (
        db.query(models.ItemComanda)
        .filter(
            models.ItemComanda.comanda_id
            == comanda.id
        )
        .order_by(
            models.ItemComanda.id.asc()
        )
        .all()
    )


@router.post(
    "/{comanda_id}/itens/{item_id}/usar-plano"
)
def usar_plano_no_item(
    comanda_id: int,
    item_id: int,
    dados: UsarPlanoItemComandaRequest,
    db: Session = Depends(get_db),
    usuario_logado=Depends(
        admin_gerente_recepcao_ou_barbeiro
    )
):
    return usar_plano_em_item_comanda_service(
        db=db,
        comanda_id=comanda_id,
        item_id=item_id,
        assinatura_id=dados.assinatura_id,
        usuario_logado=usuario_logado
    )


@router.put(
    "/{comanda_id}/fechar"
)
def fechar_comanda(
    comanda_id: int,
    dados: FecharComanda,
    db: Session = Depends(get_db),
    usuario_logado=Depends(
        admin_gerente_recepcao_ou_barbeiro
    )
):
    return fechar_comanda_service(
        db=db,
        comanda_id=comanda_id,
        forma_pagamento=dados.forma_pagamento,
        usuario_logado=usuario_logado,
        com20_manual=True,
    )

@router.delete("/{comanda_id}/itens/{item_id}")
def remover_item_comanda(comanda_id: int, item_id: int, db: Session = Depends(get_db), usuario_logado=Depends(admin_gerente_recepcao_ou_barbeiro)):
    return remover_item_comanda_service(db, comanda_id, item_id, usuario_logado)

@router.put("/{comanda_id}/cancelar")
def cancelar_comanda(comanda_id: int, db: Session = Depends(get_db), usuario_logado=Depends(admin_gerente_recepcao_ou_barbeiro)):
    return cancelar_comanda_service(db, comanda_id, usuario_logado)


@router.post("/{comanda_id}/cancelar-cobranca-online")
def cancelar_cobranca_online_comanda(
    comanda_id: int,
    db: Session = Depends(get_db),
    usuario_logado=Depends(admin_gerente_ou_recepcao),
):
    return cancelar_cobranca_comanda_service(
        db, comanda_id, usuario_logado
    )


@router.delete("/{comanda_id}")
def excluir_comanda_teste(
    comanda_id: int,
    db: Session = Depends(get_db),
    usuario_logado=Depends(admin_ou_gerente),
):
    return excluir_comanda_teste_service(
        db, comanda_id, usuario_logado
    )
