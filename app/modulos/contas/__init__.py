from app.modulos.contas import models
from app.modulos.contas.routes import criar_router, criar_router_admin, criar_router_interno_contas
from app.modulos.contas.service import ContaService


def registrar(app, bus, container) -> None:
    servico = ContaService((lambda: container.perfis) if container.distribuido else None)
    container.registrar_autenticacao(servico)
    app.include_router(criar_router(servico))
    app.include_router(criar_router_admin(servico))
    app.include_router(criar_router_interno_contas(servico), include_in_schema=False)
