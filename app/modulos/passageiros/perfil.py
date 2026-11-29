import base64
import binascii
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Date, DateTime, LargeBinary, String, delete, select
from sqlalchemy.orm import Mapped, mapped_column

from app.banco import Base, agora, sessao
from app.imagens import TAMANHO_MAXIMO_FOTO, TIPOS_DE_IMAGEM, ImagemInvalida, validar_imagem
from app.interno import criar_router_interno, limitar_corpo

CAMPOS_PESSOAIS = ("telefone", "data_nascimento", "documento", "cidade", "estado", "pais")
MAXIMO_IDS = 200
MAXIMO_BASE64_FOTO = (TAMANHO_MAXIMO_FOTO + 2) // 3 * 4
MAXIMO_CORPO_FOTO = MAXIMO_BASE64_FOTO + 1024
MAXIMO_CORPO = 16 * 1024


class PerfilPassageiro(Base):
    __tablename__ = "passageiros_perfil"

    usuario_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    telefone: Mapped[str | None] = mapped_column(String(20), default=None)
    data_nascimento: Mapped[date | None] = mapped_column(Date, default=None)
    documento: Mapped[str | None] = mapped_column(String(30), default=None)
    cidade: Mapped[str | None] = mapped_column(String(80), default=None)
    estado: Mapped[str | None] = mapped_column(String(40), default=None)
    pais: Mapped[str | None] = mapped_column(String(60), default=None)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=agora)


class FotoPassageiro(Base):
    __tablename__ = "passageiros_foto"

    usuario_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    tipo: Mapped[str] = mapped_column(String(20))
    conteudo: Mapped[bytes] = mapped_column(LargeBinary)
    atualizada_em: Mapped[datetime] = mapped_column(DateTime, default=agora)


class PerfilService:
    def obter(self, ids: list[int]) -> dict[int, dict]:
        if not ids:
            return {}
        with sessao() as s:
            perfis = {p.usuario_id: p for p in s.scalars(select(PerfilPassageiro).where(PerfilPassageiro.usuario_id.in_(ids)))}
            fotos = set(s.scalars(select(FotoPassageiro.usuario_id).where(FotoPassageiro.usuario_id.in_(ids))))
        return {
            usuario_id: {
                **{campo: getattr(perfis[usuario_id], campo) if usuario_id in perfis else None for campo in CAMPOS_PESSOAIS},
                "tem_foto": usuario_id in fotos,
            }
            for usuario_id in set(ids)
            if usuario_id in perfis or usuario_id in fotos
        }

    def salvar(self, usuario_id: int, dados: dict) -> None:
        with sessao() as s:
            perfil = s.get(PerfilPassageiro, usuario_id) or PerfilPassageiro(usuario_id=usuario_id)
            for campo in CAMPOS_PESSOAIS:
                if campo in dados:
                    setattr(perfil, campo, dados[campo])
            perfil.atualizado_em = agora()
            s.add(perfil)
            s.commit()

    def apagar(self, usuario_id: int) -> None:
        with sessao() as s:
            s.execute(delete(PerfilPassageiro).where(PerfilPassageiro.usuario_id == usuario_id))
            s.execute(delete(FotoPassageiro).where(FotoPassageiro.usuario_id == usuario_id))
            s.commit()

    def obter_foto(self, usuario_id: int) -> tuple[bytes, str] | None:
        with sessao() as s:
            foto = s.get(FotoPassageiro, usuario_id)
            return (foto.conteudo, foto.tipo) if foto else None

    def salvar_foto(self, usuario_id: int, conteudo: bytes, tipo: str) -> None:
        with sessao() as s:
            foto = s.get(FotoPassageiro, usuario_id) or FotoPassageiro(usuario_id=usuario_id)
            foto.tipo, foto.conteudo, foto.atualizada_em = tipo, conteudo, agora()
            s.add(foto)
            s.commit()

    def remover_foto(self, usuario_id: int) -> None:
        with sessao() as s:
            s.execute(delete(FotoPassageiro).where(FotoPassageiro.usuario_id == usuario_id))
            s.commit()


class _Estrito(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IdsIn(_Estrito):
    ids: list[int] = Field(max_length=MAXIMO_IDS)


class UsuarioIn(_Estrito):
    usuario_id: int = Field(gt=0)


class PerfilIn(UsuarioIn):
    telefone: str | None = Field(default=None, max_length=20)
    data_nascimento: date | None = None
    documento: str | None = Field(default=None, max_length=30)
    cidade: str | None = Field(default=None, max_length=80)
    estado: str | None = Field(default=None, max_length=40)
    pais: str | None = Field(default=None, max_length=60)


class FotoIn(UsuarioIn):
    tipo: Literal[TIPOS_DE_IMAGEM]
    conteudo: str = Field(max_length=MAXIMO_BASE64_FOTO)


def _serializar(perfil: dict) -> dict:
    nascimento = perfil["data_nascimento"]
    return {**perfil, "data_nascimento": nascimento.isoformat() if nascimento else None}


def criar_router(servico: PerfilService) -> APIRouter:
    router = criar_router_interno()
    corpo_pequeno = [Depends(limitar_corpo(MAXIMO_CORPO))]

    @router.post("/perfis/obter", dependencies=corpo_pequeno)
    def obter(dados: IdsIn) -> dict:
        return {"perfis": {str(chave): _serializar(valor) for chave, valor in servico.obter(dados.ids).items()}}

    @router.post("/perfis/salvar", status_code=status.HTTP_204_NO_CONTENT, dependencies=corpo_pequeno)
    def salvar(dados: PerfilIn) -> None:
        servico.salvar(dados.usuario_id, dados.model_dump(exclude_unset=True, exclude={"usuario_id"}))

    @router.post("/perfis/apagar", status_code=status.HTTP_204_NO_CONTENT, dependencies=corpo_pequeno)
    def apagar(dados: UsuarioIn) -> None:
        servico.apagar(dados.usuario_id)

    @router.post("/fotos/obter", dependencies=corpo_pequeno)
    def obter_foto(dados: UsuarioIn) -> dict:
        foto = servico.obter_foto(dados.usuario_id)
        if foto is None:
            return {"foto": None}
        conteudo, tipo = foto
        return {"foto": {"tipo": tipo, "conteudo": base64.b64encode(conteudo).decode()}}

    @router.post("/fotos/salvar", status_code=status.HTTP_204_NO_CONTENT,
                 dependencies=[Depends(limitar_corpo(MAXIMO_CORPO_FOTO))])
    def salvar_foto(dados: FotoIn) -> None:
        try:
            conteudo = base64.b64decode(dados.conteudo, validate=True)
            tipo = validar_imagem(conteudo)
        except (binascii.Error, ValueError, ImagemInvalida):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Imagem inválida")
        if tipo != dados.tipo:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Imagem inválida")
        servico.salvar_foto(dados.usuario_id, conteudo, tipo)

    @router.post("/fotos/remover", status_code=status.HTTP_204_NO_CONTENT, dependencies=corpo_pequeno)
    def remover_foto(dados: UsuarioIn) -> None:
        servico.remover_foto(dados.usuario_id)

    return router
