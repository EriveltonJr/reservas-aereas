from collections.abc import Iterable
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.banco import configurar, criar_tabelas
from app.barramento import Barramento
from app.clientes import AutenticacaoHTTP, PassageirosHTTP, PerfisHTTP, ServicoIndisponivel
from app.contratos import Container, PassageiroFalso, carregar_modulos
from app.distribuido import (
    CanalInterno,
    EncaminhadorHTTP,
    ler_modulos,
    ler_pares,
    modo_distribuido,
    servir_site,
)
from app.interno import criar_router_eventos
from app.seguranca import aplicar_cabecalhos_de_seguranca

WEB = Path(__file__).parent / "web"


def criar_app(
    url: str | None = None,
    modulos: Iterable[str] | None = None,
    *,
    distribuido: bool | None = None,
    pares: dict[str, str] | None = None,
    http: httpx.Client | None = None,
) -> FastAPI:
    if modulos is None:
        modulos = ler_modulos()
    if distribuido is None:
        distribuido = modo_distribuido()
    if pares is None:
        pares = ler_pares() if distribuido else {}
    engine = configurar(url)
    bus = Barramento()
    container = Container(engine, bus, PassageiroFalso())
    container.distribuido = distribuido
    app = FastAPI(title="ELVoo · Reservas Aéreas")
    app.state.container = container
    app.state.bus = bus
    aplicar_cabecalhos_de_seguranca(app)

    if not distribuido or servir_site():
        @app.get("/", include_in_schema=False)
        def pagina() -> FileResponse:
            return FileResponse(WEB / "index.html")

        app.mount("/static", StaticFiles(directory=WEB), name="static")

    locais = carregar_modulos(app, bus, container, modulos)
    if distribuido:
        canal = CanalInterno(http)
        app.state.canal = canal
        bus.encaminhador = EncaminhadorHTTP(pares, locais, canal)
        if container.autenticacao is None and "contas" in pares:
            container.registrar_autenticacao(AutenticacaoHTTP(pares["contas"], canal))
        if "passageiros" not in locais:
            if "passageiros" in pares:
                container.registrar_passageiros(PassageirosHTTP(pares["passageiros"], canal))
                container.registrar_perfis(PerfisHTTP(pares["passageiros"], canal))
            elif "reservas" in locais:
                raise RuntimeError("Reservas precisa do módulo passageiros neste processo ou em RESERVAS_PARES")
    app.include_router(criar_router_eventos(bus, locais), include_in_schema=False)

    @app.exception_handler(ServicoIndisponivel)
    def servico_indisponivel(_request: Request, _erro: ServicoIndisponivel) -> JSONResponse:
        return JSONResponse(
            {"detail": "Serviço temporariamente indisponível. Tente novamente em instantes."},
            status_code=503,
            headers={"Retry-After": "10"},
        )

    criar_tabelas(engine)
    return app
