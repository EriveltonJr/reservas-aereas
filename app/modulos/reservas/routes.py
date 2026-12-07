from fastapi import APIRouter, Depends, HTTPException, status

from app.contratos import DadosPassageiroDivergentes, UsuarioAutenticado
from app.modulos.reservas.schemas import ReservaIn
from app.modulos.reservas.service import (
    CancelamentoNaoPermitido,
    PassageiroJaReservado,
    ReservaNaoEncontrada,
    ReservaService,
)
from app.paginacao import Pagina, pagina_de, pagina_opcional
from app.seguranca import exigir_usuario

NAO_ENCONTRADA = "Reserva não encontrada"


def criar_router(servico: ReservaService) -> APIRouter:
    router = APIRouter(prefix="/reservas", tags=["reservas"])

    @router.post("", status_code=status.HTTP_201_CREATED)
    def criar_reserva(dados: ReservaIn, usuario: UsuarioAutenticado = Depends(exigir_usuario)) -> dict:
        passageiro = dados.passageiro
        try:
            return servico.criar(
                dados.voo_id, dados.assento, passageiro.nome, passageiro.documento, passageiro.email, usuario.id
            )
        except DadosPassageiroDivergentes:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "O nome do passageiro não confere com o documento informado. Use o nome como está no documento.",
            )
        except PassageiroJaReservado:
            raise HTTPException(status.HTTP_409_CONFLICT, "Este passageiro já tem uma reserva ativa neste voo")
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Documento do passageiro inválido")

    @router.get("")
    def listar_reservas(
        usuario: UsuarioAutenticado = Depends(exigir_usuario),
        pagina: Pagina | None = Depends(pagina_opcional),
    ) -> list[dict] | dict:
        if pagina is None:
            return servico.listar(usuario)
        return pagina_de(servico.listar(usuario, pagina), servico.contar(usuario), pagina)

    @router.get("/{reserva_id}")
    def obter_reserva(reserva_id: int, usuario: UsuarioAutenticado = Depends(exigir_usuario)) -> dict:
        reserva = servico.obter(reserva_id, usuario)
        if reserva is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, NAO_ENCONTRADA)
        return reserva

    @router.post("/{reserva_id}/cancelar")
    def cancelar_reserva(reserva_id: int, usuario: UsuarioAutenticado = Depends(exigir_usuario)) -> dict:
        try:
            return servico.solicitar_cancelamento(reserva_id, usuario)
        except ReservaNaoEncontrada:
            raise HTTPException(status.HTTP_404_NOT_FOUND, NAO_ENCONTRADA)
        except CancelamentoNaoPermitido as erro:
            raise HTTPException(status.HTTP_409_CONFLICT, str(erro))

    return router
