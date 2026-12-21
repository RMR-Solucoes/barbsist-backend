"""Opt-in administrativo V2. Não ativa processamento financeiro."""
import os
import re
from services.com12_ativacao import api_consulta_producao

def tenants_admin(env=None):
    e=os.environ if env is None else env
    if not api_consulta_producao(e) or e.get("BARBSIST_COM20_ADMIN_PRODUCAO","").strip().upper()!="SIM":
        return frozenset()
    raw=e.get("BARBSIST_COM20_TENANTS","").strip()
    if not re.fullmatch(r"[1-9][0-9]*(?:,[1-9][0-9]*)*",raw):
        return frozenset()
    return frozenset(int(i) for i in raw.split(","))

def admin_habilitado(tenant,env=None):
    return type(tenant) is int and tenant in tenants_admin(env)
