import secrets
from collections.abc import Callable, Iterable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.barramento import Barramento, Envelope
from app.contratos import ORDEM_MODULOS
from app.distribuido import CABECALHO_CHAVE, Deduplicador, EventoInvalido, chave_interna, envelope_para_json, evento_de_json


def exigir_chave_interna(chave: str | None = Header(default=None, alias=CABECALHO_CHAVE)) -> None:
    esperada = chave_interna()
    if not esperada:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Comunicação interna desativada")
    if not chave:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Chave interna ausente")
    if not secrets.compare_digest(chave.encode(), esperada.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Chave interna inválida")


MAXIMO_CORPO_EVENTO = 64 * 1024


def limitar_corpo(maximo: int) -> Callable[[Request], None]:
    def verificar(request: Request) -> None:
        tamanho = request.headers.get("content-length")
        if tamanho is None or not tamanho.isdigit():
            raise HTTPException(status.HTTP_411_LENGTH_REQUIRED, "Informe o tamanho do corpo")
        if int(tamanho) > maximo:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Corpo grande demais")

    return verificar


def criar_router_interno() -> APIRouter:
    return APIRouter(prefix="/interno", include_in_schema=False, dependencies=[Depends(exigir_chave_interna)])


class EnvelopeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    tipo: str = Field(max_length=40)
    dados: dict[str, Any]
    ja_entregue: list[str] = Field(default_factory=list, max_length=len(ORDEM_MODULOS))


def criar_router_eventos(bus: Barramento, locais: Iterable[str]) -> APIRouter:
    router = criar_router_interno()
    locais = tuple(locais)
    deduplicador = Deduplicador()

    @router.post("/eventos", dependencies=[Depends(limitar_corpo(MAXIMO_CORPO_EVENTO))])
    def receber(corpo: EnvelopeIn) -> dict:
        if not set(corpo.ja_entregue) <= set(ORDEM_MODULOS):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Módulo desconhecido")
        try:
            evento = evento_de_json(corpo.tipo, corpo.dados)
        except EventoInvalido as erro:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(erro))
        event_id = str(corpo.event_id)

        def processar() -> list[dict]:
            derivados = bus.receber(Envelope(evento, event_id, tuple(corpo.ja_entregue)))
            return [envelope_para_json(Envelope(d.evento, d.id, locais)) for d in derivados]

        try:
            return {"eventos": deduplicador.executar(event_id, processar)}
        except TimeoutError:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Evento em processamento")

    return router
