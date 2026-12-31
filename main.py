import os

from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from datetime import datetime
from routers import usuarios, mercado_pago, barbsist_assinaturas, admin_assinaturas_saas, admin_plataforma
from routers import financeiro_plataforma
from routers import dashboard
from routers import publico

from parceiros.router_parceiros import router as parceiros_router
from parceiros.router_portal_parceiro import router as portal_parceiro_router
from portal_cliente.router import router as portal_cliente_router

from routers import (
    barbearia,
    clientes,
    barbeiros,
    servicos,
    produtos,
    comandas,
    vendas,
    caixa,
    comissoes,
    auth,
    estilos,
    agendamentos,
    planos,
    configuracao_funcionamento_router,
    barbeiro_disponibilidade_router,
    agendamento_online,
    contas_receber,
    contas_pagar,
    financeiro

)

from database import Base, engine, get_db
import models

from schemas import (
    RegistrarPagamentoPlanoRequest,

    ClienteCreate,
    ClienteResponse,

    BarbeiroCreate,
    BarbeiroResponse,

    ServicoCreate,
    ServicoResponse,

    ProdutoCreate,
    ProdutoResponse,

    ComandaCreate,
    ComandaResponse,

    AdicionarServicoComanda,
    AdicionarProdutoComanda,
    ItemComandaResponse,
    FecharComanda,
    CaixaResponse,
    ComissaoResponse
)


AMBIENTE = os.getenv("AMBIENTE", "desenvolvimento").strip().lower()
EM_PRODUCAO = (
    AMBIENTE in {"producao", "production", "prod"}
    or bool(os.getenv("RAILWAY_ENVIRONMENT_ID"))
    or bool(os.getenv("RAILWAY_SERVICE_ID"))
)
AUTO_CREATE_TABLES = os.getenv("BARBSIST_AUTO_CREATE_TABLES", "SIM").strip().upper() == "SIM"

# Em desenvolvimento, facilita a criação inicial do SQLite.
# Em produção, o schema deve ser controlado por migrações versionadas.
if not EM_PRODUCAO and AUTO_CREATE_TABLES:
    Base.metadata.create_all(bind=engine)

app = FastAPI(
    title="Sistema Barbearia",
    description="Backend inicial do sistema de gestão para barbearia",
    version="1.0.0"
)

# ACADEMY06: catálogo didático, sem banco
if __package__:
    from .barbsist_academy import router as academy_public_router
else:
    from barbsist_academy import router as academy_public_router
app.include_router(academy_public_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3001",
        "https://barbsist-frontend.vercel.app",
        "https://barbsist.com.br",
        "https://www.barbsist.com.br",
        "https://barbsist-frontend-dkpauelg2-aulaipros-projects.vercel.app",
    ],
    allow_origin_regex=(
        r"https://barbsist-frontend-[a-z0-9-]+"
        r"-aulaipros-projects\.vercel\.app"
    ),
    expose_headers=["X-BarbSist-Push-Token"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/")
def home():
    return {
        "sistema": "Sistema Barbearia",
        "status": "online",
        "fase": "Fase 1 - Backend inicial"
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "mensagem": "API funcionando corretamente"
    }


app.include_router(clientes.router)
app.include_router(barbeiros.router)
app.include_router(servicos.router)
app.include_router(produtos.router)
app.include_router(comandas.router)
app.include_router(vendas.router)
app.include_router(caixa.router)
app.include_router(comissoes.router)
app.include_router(auth.router)
app.include_router(estilos.router)
app.include_router(agendamentos.router)
app.include_router(planos.router)
app.include_router(configuracao_funcionamento_router.router)
app.include_router(barbeiro_disponibilidade_router.router)
app.include_router(agendamento_online.router)
app.include_router(barbearia.router)
app.include_router(contas_receber.router)
app.include_router(contas_pagar.router)
app.include_router(financeiro.router)
app.include_router(dashboard.router)
app.include_router(publico.router)

app.include_router(usuarios.router)
app.include_router(mercado_pago.router)

app.include_router(barbsist_assinaturas.router)
app.include_router(admin_assinaturas_saas.router)
app.include_router(admin_plataforma.router)
app.include_router(financeiro_plataforma.router)
app.include_router(parceiros_router)
app.include_router(portal_parceiro_router)
app.include_router(portal_cliente_router)

# PUSH-01B: canal isolado, desativado por padrao. Nao executa migracoes ou worker.
if os.getenv("BARBSIST_PUSH_API_ATIVA", "").strip().lower() in ("1", "true", "sim"):
    from barbsist_push.router import router as _push_router
    app.include_router(_push_router)

# F2.3J - API de notificacoes.
# Desativada por padrao ate migracao e homologacao HTTP.
import os as _barbsist_notificacoes_os

if _barbsist_notificacoes_os.getenv(
    "BARBSIST_NOTIFICACOES_API_ATIVA", ""
).strip().lower() in ("1", "true", "sim"):
    from notificacoes.router import router as _notificacoes_router

    app.include_router(_notificacoes_router)

# COM12-C: somente API administrativa candidata local.
from services.com12_ativacao import api_local as _com12_api_local
if _com12_api_local():
    from routers import comissoes_v2
    app.include_router(comissoes_v2.router)
else:
    from services.com12_ativacao import api_consulta_producao as _com12_consulta
    if _com12_consulta():
        from routers import comissoes_v2_consulta
        app.include_router(comissoes_v2_consulta.router)
        from routers import comissoes_v2_admin
        app.include_router(comissoes_v2_admin.router)
        from routers import devolucoes
        app.include_router(devolucoes.router)
