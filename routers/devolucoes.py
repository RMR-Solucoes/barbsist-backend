"""Contrato de devolucao integral V1. Nao existe chamada a provedor financeiro."""
import logging
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, Field
from auth.permissions import admin_ou_gerente
from database import get_db
from services.com11_transacional import FalhaComissao
from services.com20_devolucao_permissoes import identidade, habilitado
from services.com20_devolucao_venda import devolver_venda
from services.com20_devolucao_comanda import devolver_comanda

router=APIRouter(tags=['Devolucao integral de produtos'])

class ConfirmacaoDevolucao(BaseModel):
    model_config=ConfigDict(extra='forbid')
    referencia: StrictStr=Field(min_length=5,max_length=94)
    motivo: StrictStr=Field(min_length=3,max_length=500)
    valor_confirmado: StrictStr=Field(min_length=4,max_length=15)
    devolucao_confirmada: StrictBool
    produtos_recebidos: StrictBool

def _executar(db,u,tipo,oid,*,dados=None):
    fn,kw=(devolver_venda,{'venda_id':oid}) if tipo=='VENDA' else (devolver_comanda,{'comanda_id':oid})
    ident=identidade(u,tipo,oid)
    try:
        if dados is None:
            if not habilitado(ident['barbearia_id']):
                return {**ident,'habilitado':False,'elegivel':False,'motivo':'Devolucao ainda nao habilitada'}
            try:
                with db.no_autoflush:
                    return fn(db,usuario=u,consulta=True,**kw)
            except HTTPException as exc:
                if exc.status_code in (409,503):
                    return {**ident,'habilitado':exc.status_code!=503,'elegivel':False,
                            'motivo':'Registro nao elegivel para devolucao integral' if exc.status_code==409 else 'Estrutura de devolucao indisponivel'}
                raise
            except FalhaComissao:
                return {**ident,'habilitado':True,'elegivel':False,'motivo':'Registro exige conciliacao'}
        result=fn(db,usuario=u,**kw,**dados.model_dump())
        db.commit()
        return result
    except HTTPException:
        db.rollback()
        raise
    except FalhaComissao:
        db.rollback()
        raise HTTPException(409,'Devolucao exige conciliacao') from None
    except Exception as exc:
        db.rollback()
        # Do not expose SQL, personal details or supplied evidence.
        logging.getLogger(__name__).error('Devolucao interrompida: %s',type(exc).__name__)
        raise HTTPException(500,'Nao foi possivel confirmar a devolucao') from None
    finally:
        if dados is None:
            # GET takes the same short-lived consistency locks, but never commits,
            # flushes or modifies the operational data.
            db.rollback()

@router.get('/vendas/{venda_id}/devolucao')
def consultar_venda(venda_id:int,response:Response,db=Depends(get_db),u=Depends(admin_ou_gerente)):
    response.headers['Cache-Control']='no-store'
    return _executar(db,u,'VENDA',venda_id)

@router.post('/vendas/{venda_id}/devolucao')
def registrar_venda(venda_id:int,dados:ConfirmacaoDevolucao,db=Depends(get_db),u=Depends(admin_ou_gerente)):
    return _executar(db,u,'VENDA',venda_id,dados=dados)

@router.get('/comandas/{comanda_id}/devolucao')
def consultar_comanda(comanda_id:int,response:Response,db=Depends(get_db),u=Depends(admin_ou_gerente)):
    response.headers['Cache-Control']='no-store'
    return _executar(db,u,'COMANDA',comanda_id)

@router.post('/comandas/{comanda_id}/devolucao')
def registrar_comanda(comanda_id:int,dados:ConfirmacaoDevolucao,db=Depends(get_db),u=Depends(admin_ou_gerente)):
    return _executar(db,u,'COMANDA',comanda_id,dados=dados)
