import re
from dataclasses import asdict
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.contratos import UsuarioAutenticado
from app.interno import criar_router_interno
from app.paginacao import Pagina, pagina_de, pagina_opcional
from app.modulos.contas.service import (
    ContaDesativada,
    ContaJaExiste,
    ContaService,
    CredenciaisInvalidas,
    FotoInvalida,
    MuitasTentativas,
    OperacaoNaoPermitida,
)
from app.seguranca import (
    COOKIE_SESSAO,
    apagar_cookie_sessao,
    exigir_admin,
    exigir_origem_propria,
    exigir_usuario,
    gravar_cookie_sessao,
)

PADRAO_EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


def validar_senha(senha: str) -> str:
    if not re.search(r"[A-Za-z]", senha) or not re.search(r"\d", senha):
        raise ValueError("A senha precisa ter letras e números")
    return senha


class CadastroIn(BaseModel):
    nome: str = Field(min_length=2, max_length=120)
    email: str = Field(max_length=120, pattern=PADRAO_EMAIL)
    senha: str = Field(min_length=8, max_length=128)
    aceite_termos: bool

    @field_validator("senha")
    @classmethod
    def senha_forte(cls, senha: str) -> str:
        return validar_senha(senha)

    @field_validator("aceite_termos")
    @classmethod
    def termos_aceitos(cls, aceite: bool) -> bool:
        if not aceite:
            raise ValueError("É preciso aceitar os termos de uso e a política de privacidade")
        return aceite


class EntrarIn(BaseModel):
    email: str = Field(max_length=120)
    senha: str = Field(max_length=128)


class TrocarSenhaIn(BaseModel):
    senha_atual: str = Field(max_length=128)
    nova_senha: str = Field(min_length=8, max_length=128)

    @field_validator("nova_senha")
    @classmethod
    def senha_forte(cls, senha: str) -> str:
        return validar_senha(senha)


class PerfilIn(BaseModel):
    nome: str | None = Field(default=None, min_length=2, max_length=120)
    telefone: str | None = Field(default=None, max_length=20, pattern=r"^\+?[\d\s()\-]{8,20}$")
    data_nascimento: date | None = None
    documento: str | None = Field(default=None, min_length=5, max_length=30, pattern=r"^[A-Za-z0-9.\-]+$")
    cidade: str | None = Field(default=None, max_length=80)
    estado: str | None = Field(default=None, max_length=40)
    pais: str | None = Field(default=None, max_length=60)

    @field_validator("*", mode="before")
    @classmethod
    def vazio_vira_nulo(cls, valor):
        if isinstance(valor, str):
            valor = " ".join(valor.split())
            return valor or None
        return valor

    @field_validator("nome")
    @classmethod
    def nome_obrigatorio(cls, nome: str | None) -> str:
        if nome is None:
            raise ValueError("O nome não pode ficar vazio")
        return nome

    @field_validator("data_nascimento")
    @classmethod
    def nascimento_plausivel(cls, nascimento: date | None) -> date | None:
        if nascimento and not date(1900, 1, 1) <= nascimento <= date.today():
            raise ValueError("Data de nascimento inválida")
        return nascimento


class FotoIn(BaseModel):
    imagem: str = Field(max_length=450_000)


class ConfirmarSenhaIn(BaseModel):
    senha: str = Field(max_length=128)


def criar_router(servico: ContaService) -> APIRouter:
    router = APIRouter(prefix="/auth", tags=["contas"], dependencies=[Depends(exigir_origem_propria)])

    @router.post("/cadastro", status_code=status.HTTP_201_CREATED)
    def cadastrar(dados: CadastroIn, request: Request, resposta: Response) -> dict:
        try:
            servico.cadastrar(dados.nome, dados.email, dados.senha)
        except ContaJaExiste:
            raise HTTPException(status.HTTP_409_CONFLICT, "Já existe uma conta com esse e-mail")
        token, usuario = servico.entrar(dados.email, dados.senha)
        gravar_cookie_sessao(resposta, request, token)
        return usuario

    @router.post("/entrar")
    def entrar(dados: EntrarIn, request: Request, resposta: Response) -> dict:
        try:
            token, usuario = servico.entrar(dados.email, dados.senha)
        except MuitasTentativas as erro:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"Muitas tentativas. Tente novamente em {erro.minutos} minuto(s).",
            )
        except CredenciaisInvalidas:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "E-mail ou senha inválidos")
        except ContaDesativada:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Esta conta está desativada. Fale com o atendimento.")
        gravar_cookie_sessao(resposta, request, token)
        return usuario

    @router.post("/sair", status_code=status.HTTP_204_NO_CONTENT)
    def sair(request: Request, resposta: Response) -> None:
        token = request.cookies.get(COOKIE_SESSAO)
        if token:
            servico.sair(token)
        apagar_cookie_sessao(resposta)

    @router.get("/eu")
    def eu(usuario: UsuarioAutenticado = Depends(exigir_usuario)) -> dict:
        return servico.perfil(usuario.id)

    @router.patch("/eu")
    def atualizar_perfil(dados: PerfilIn, usuario: UsuarioAutenticado = Depends(exigir_usuario)) -> dict:
        return servico.atualizar_perfil(usuario.id, dados.model_dump(exclude_unset=True))

    @router.get("/eu/foto")
    def foto(usuario: UsuarioAutenticado = Depends(exigir_usuario)) -> Response:
        foto = servico.obter_foto(usuario.id)
        if foto is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Sem foto de perfil")
        conteudo, tipo = foto
        return Response(conteudo, media_type=tipo, headers={"Cache-Control": "private, no-store"})

    @router.put("/eu/foto", status_code=status.HTTP_204_NO_CONTENT)
    def enviar_foto(dados: FotoIn, usuario: UsuarioAutenticado = Depends(exigir_usuario)) -> None:
        try:
            servico.salvar_foto(usuario.id, dados.imagem)
        except FotoInvalida as erro:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(erro))

    @router.delete("/eu/foto", status_code=status.HTTP_204_NO_CONTENT)
    def remover_foto(usuario: UsuarioAutenticado = Depends(exigir_usuario)) -> None:
        servico.remover_foto(usuario.id)

    @router.post("/senha", status_code=status.HTTP_204_NO_CONTENT)
    def trocar_senha(dados: TrocarSenhaIn, request: Request, usuario: UsuarioAutenticado = Depends(exigir_usuario)) -> None:
        try:
            servico.alterar_senha(usuario.id, dados.senha_atual, dados.nova_senha, request.cookies.get(COOKIE_SESSAO))
        except CredenciaisInvalidas:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "A senha atual está incorreta")
        except OperacaoNaoPermitida as erro:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(erro))

    @router.post("/encerrar-conta", status_code=status.HTTP_204_NO_CONTENT)
    def encerrar_conta(
        dados: ConfirmarSenhaIn, resposta: Response, usuario: UsuarioAutenticado = Depends(exigir_usuario)
    ) -> None:
        try:
            servico.encerrar_conta(usuario.id, dados.senha)
        except CredenciaisInvalidas:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Senha incorreta")
        except OperacaoNaoPermitida as erro:
            raise HTTPException(status.HTTP_409_CONFLICT, str(erro))
        apagar_cookie_sessao(resposta)

    return router


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=200)


def criar_router_interno_contas(servico: ContaService) -> APIRouter:
    router = criar_router_interno()

    @router.post("/autenticacao/validar")
    def validar(dados: TokenIn) -> dict:
        usuario = servico.usuario_por_token(dados.token)
        return {"usuario": asdict(usuario) if usuario else None}

    return router


def criar_router_admin(servico: ContaService) -> APIRouter:
    router = APIRouter(prefix="/usuarios", tags=["contas"])

    @router.get("")
    def listar(
        _admin: UsuarioAutenticado = Depends(exigir_admin),
        pagina: Pagina | None = Depends(pagina_opcional),
    ) -> list[dict] | dict:
        if pagina is None:
            return servico.listar_usuarios()
        return pagina_de(servico.listar_usuarios(pagina), servico.contar_usuarios(), pagina)

    def mudar(usuario_id: int, ativo: bool, admin: UsuarioAutenticado) -> dict:
        try:
            return servico.definir_ativo(usuario_id, ativo, admin)
        except OperacaoNaoPermitida as erro:
            raise HTTPException(status.HTTP_409_CONFLICT, str(erro))

    @router.post("/{usuario_id}/desativar")
    def desativar(usuario_id: int, admin: UsuarioAutenticado = Depends(exigir_admin)) -> dict:
        return mudar(usuario_id, False, admin)

    @router.post("/{usuario_id}/reativar")
    def reativar(usuario_id: int, admin: UsuarioAutenticado = Depends(exigir_admin)) -> dict:
        return mudar(usuario_id, True, admin)

    @router.post("/{usuario_id}/senha-temporaria")
    def senha_temporaria(usuario_id: int, admin: UsuarioAutenticado = Depends(exigir_admin)) -> dict:
        try:
            senha, usuario = servico.definir_senha_temporaria(usuario_id, admin)
        except OperacaoNaoPermitida as erro:
            raise HTTPException(status.HTTP_409_CONFLICT, str(erro))
        return {"usuario": usuario, "senha_temporaria": senha}

    return router
