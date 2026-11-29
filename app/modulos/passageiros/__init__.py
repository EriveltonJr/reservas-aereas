from app.modulos.passageiros import interno, models, perfil
from app.modulos.passageiros.service import PassageiroService

def registrar(app, bus, container):
    del bus

    servico = PassageiroService()
    container.registrar_passageiros(servico)
    app.include_router(interno.criar_router(servico), include_in_schema=False)
    perfis = perfil.PerfilService()
    container.registrar_perfis(perfis)
    app.include_router(perfil.criar_router(perfis), include_in_schema=False)