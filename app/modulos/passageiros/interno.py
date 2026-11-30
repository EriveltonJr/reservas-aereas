from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from app.contratos import DadosPassageiro, DadosPassageiroDivergentes, PassageirosContrato
from app.interno import criar_router_interno


class PassageiroIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nome: str = Field(max_length=120)
    documento: str = Field(max_length=30)
    email: str = Field(max_length=120)


def criar_router(servico: PassageirosContrato) -> APIRouter:
    router = criar_router_interno()

    @router.post("/passageiros")
    def criar_ou_validar(dados: PassageiroIn) -> dict:
        try:
            return {"id": servico.criar_ou_validar(DadosPassageiro(dados.nome, dados.documento, dados.email))}
        except DadosPassageiroDivergentes:
            raise HTTPException(status.HTTP_409_CONFLICT, "Dados do passageiro divergentes")
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Documento inválido")

    return router
