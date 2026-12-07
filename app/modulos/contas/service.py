import base64
import binascii
import re
import secrets
import threading
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.banco import agora, iso_utc, sessao
from app.clientes import ServicoIndisponivel
from app.contratos import PerfisContrato, UsuarioAutenticado
from app.imagens import ImagemInvalida, validar_imagem
from app.modulos.contas.models import ADMIN, CLIENTE, FotoPerfil, Sessao, Usuario
from app.modulos.contas.perfis import CAMPOS_PESSOAIS, PerfisLocais, perfil_vazio
from app.paginacao import Pagina, recortar
from app.politicas import BLOQUEIO_LOGIN_MINUTOS, SESSAO_HORAS, TENTATIVAS_LOGIN
from app.seguranca import gerar_hash_senha, hash_token, verificar_senha

_HASH_FICTICIO = gerar_hash_senha(secrets.token_hex(16))
DOMINIO_ENCERRADAS = "@contas.elvoo.invalid"
CAMPOS_PERFIL = ("nome", *CAMPOS_PESSOAIS)


class ContaJaExiste(Exception):
    pass


class CredenciaisInvalidas(Exception):
    pass


class ContaDesativada(Exception):
    pass


class OperacaoNaoPermitida(Exception):
    pass


class FotoInvalida(Exception):
    pass


class MuitasTentativas(Exception):
    def __init__(self, minutos: int) -> None:
        super().__init__(minutos)
        self.minutos = minutos


def _publico(usuario: Usuario) -> dict:
    return {"id": usuario.id, "nome": usuario.nome, "email": usuario.email, "papel": usuario.papel}


def gerar_senha_temporaria() -> str:
    letras = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz") for _ in range(6))
    numeros = "".join(secrets.choice("23456789") for _ in range(4))
    return f"{letras}-{numeros}"


class ContaService:
    def __init__(self, perfis_remotos: Callable[[], PerfisContrato | None] | None = None) -> None:
        self._perfis_locais = PerfisLocais()
        self._perfis_remotos = perfis_remotos
        self._falhas: dict[str, list] = {}
        self._trava = threading.Lock()

    def _perfis(self) -> PerfisContrato:
        if self._perfis_remotos is None:
            return self._perfis_locais
        perfis = self._perfis_remotos()
        if perfis is None:
            raise ServicoIndisponivel
        return perfis

    def cadastrar(self, nome: str, email: str, senha: str, papel: str = CLIENTE) -> dict:
        usuario = Usuario(nome=nome.strip(), email=email.strip().lower(), senha_hash=gerar_hash_senha(senha), papel=papel)
        with sessao() as s:
            try:
                s.add(usuario)
                s.commit()
            except IntegrityError as erro:
                raise ContaJaExiste from erro
            return _publico(usuario)

    def criar_admin(self, nome: str, email: str, senha: str) -> dict:
        email = email.strip().lower()
        with sessao() as s:
            usuario = s.scalar(select(Usuario).where(Usuario.email == email))
            if usuario is None:
                usuario = Usuario(nome=nome.strip(), email=email)
                s.add(usuario)
            usuario.senha_hash = gerar_hash_senha(senha)
            usuario.papel = ADMIN
            usuario.ativo = True
            s.commit()
            return _publico(usuario)

    def entrar(self, email: str, senha: str) -> tuple[str, dict]:
        email = email.strip().lower()
        self._verificar_bloqueio(email)
        with sessao() as s:
            usuario = s.scalar(select(Usuario).where(Usuario.email == email))
            valida = verificar_senha(senha, usuario.senha_hash if usuario else _HASH_FICTICIO)
            if usuario is None or not valida:
                self._registrar_falha(email)
                raise CredenciaisInvalidas
            if not usuario.ativo:
                raise ContaDesativada
            self._limpar_falhas(email)
            token = secrets.token_urlsafe(32)
            s.execute(delete(Sessao).where(Sessao.usuario_id == usuario.id, Sessao.expira_em < agora()))
            s.add(Sessao(token_hash=hash_token(token), usuario_id=usuario.id,
                         expira_em=agora() + timedelta(hours=SESSAO_HORAS)))
            usuario.ultimo_acesso = agora()
            s.commit()
            return token, _publico(usuario)

    def sair(self, token: str) -> None:
        with sessao() as s:
            s.execute(delete(Sessao).where(Sessao.token_hash == hash_token(token)))
            s.commit()

    def usuario_por_token(self, token: str) -> UsuarioAutenticado | None:
        with sessao() as s:
            linha = s.execute(
                select(Usuario)
                .join(Sessao, Sessao.usuario_id == Usuario.id)
                .where(Sessao.token_hash == hash_token(token), Sessao.expira_em > agora(), Usuario.ativo.is_(True))
            ).scalar_one_or_none()
            if linha is None:
                return None
            return UsuarioAutenticado(linha.id, linha.nome, linha.email, linha.papel)

    def perfil(self, usuario_id: int) -> dict:
        with sessao() as s:
            usuario = s.get(Usuario, usuario_id)
            conta = {**_publico(usuario), "trocar_senha": usuario.trocar_senha, "criado_em": iso_utc(usuario.criado_em)}
        try:
            pessoais = self._perfis().obter([usuario_id]).get(usuario_id) or perfil_vazio()
        except ServicoIndisponivel:
            pessoais = perfil_vazio()
        nascimento = pessoais["data_nascimento"]
        return {
            **conta,
            **{campo: pessoais[campo] for campo in CAMPOS_PESSOAIS},
            "data_nascimento": nascimento.isoformat() if nascimento else None,
            "tem_foto": pessoais["tem_foto"],
        }

    def atualizar_perfil(self, usuario_id: int, dados: dict) -> dict:
        pessoais = {campo: dados[campo] for campo in CAMPOS_PESSOAIS if campo in dados}
        if pessoais:
            self._perfis().salvar(usuario_id, pessoais)
        if "nome" in dados:
            with sessao() as s:
                s.get(Usuario, usuario_id).nome = dados["nome"]
                s.commit()
        return self.perfil(usuario_id)

    def salvar_foto(self, usuario_id: int, imagem: str) -> None:
        cabecalho, _, dados = imagem.partition(",")
        if not re.fullmatch(r"data:image/(jpeg|png|webp);base64", cabecalho):
            raise FotoInvalida("Envie uma imagem JPG, PNG ou WebP")
        try:
            conteudo = base64.b64decode(dados, validate=True)
        except (binascii.Error, ValueError) as erro:
            raise FotoInvalida("Imagem corrompida") from erro
        try:
            tipo = validar_imagem(conteudo)
        except ImagemInvalida as erro:
            raise FotoInvalida(str(erro)) from erro
        self._perfis().salvar_foto(usuario_id, conteudo, tipo)

    def obter_foto(self, usuario_id: int) -> tuple[bytes, str] | None:
        return self._perfis().obter_foto(usuario_id)

    def remover_foto(self, usuario_id: int) -> None:
        self._perfis().remover_foto(usuario_id)

    def alterar_senha(self, usuario_id: int, senha_atual: str, nova_senha: str, token_atual: str | None) -> None:
        with sessao() as s:
            usuario = s.get(Usuario, usuario_id)
            if usuario is None or not verificar_senha(senha_atual, usuario.senha_hash):
                raise CredenciaisInvalidas
            if verificar_senha(nova_senha, usuario.senha_hash):
                raise OperacaoNaoPermitida("A nova senha precisa ser diferente da atual")
            usuario.senha_hash = gerar_hash_senha(nova_senha)
            usuario.trocar_senha = False
            outras = delete(Sessao).where(Sessao.usuario_id == usuario_id)
            if token_atual:
                outras = outras.where(Sessao.token_hash != hash_token(token_atual))
            s.execute(outras)
            s.commit()

    def encerrar_conta(self, usuario_id: int, senha: str) -> None:
        with sessao() as s:
            usuario = s.get(Usuario, usuario_id)
            if usuario is None or not verificar_senha(senha, usuario.senha_hash):
                raise CredenciaisInvalidas
            if usuario.papel == ADMIN:
                raise OperacaoNaoPermitida("Contas de administrador não podem ser encerradas pelo site")
        self._perfis().apagar(usuario_id)
        with sessao() as s:
            usuario = s.get(Usuario, usuario_id)
            usuario.nome = "Conta encerrada"
            usuario.email = f"encerrada-{usuario.id}{DOMINIO_ENCERRADAS}"
            usuario.senha_hash = gerar_hash_senha(secrets.token_urlsafe(24))
            usuario.ativo = False
            for campo in CAMPOS_PESSOAIS:
                setattr(usuario, campo, None)
            s.execute(delete(FotoPerfil).where(FotoPerfil.usuario_id == usuario_id))
            s.execute(delete(Sessao).where(Sessao.usuario_id == usuario_id))
            s.commit()

    def contar_usuarios(self) -> int:
        with sessao() as s:
            return s.scalar(select(func.count()).select_from(Usuario).where(Usuario.email.not_like(f"%{DOMINIO_ENCERRADAS}")))

    def listar_usuarios(self, pagina: Pagina | None = None) -> list[dict]:
        consulta = select(Usuario).where(Usuario.email.not_like(f"%{DOMINIO_ENCERRADAS}")).order_by(Usuario.id.desc())
        with sessao() as s:
            usuarios = list(s.scalars(recortar(consulta, pagina, 500)))
        try:
            pessoais = self._perfis().obter([u.id for u in usuarios])
        except ServicoIndisponivel:
            pessoais = {}
        lista = []
        for u in usuarios:
            perfil = pessoais.get(u.id) or perfil_vazio()
            lista.append({
                **_publico(u),
                "ativo": u.ativo,
                "trocar_senha": u.trocar_senha,
                "telefone": perfil["telefone"],
                "cidade": perfil["cidade"],
                "estado": perfil["estado"],
                "criado_em": iso_utc(u.criado_em),
                "ultimo_acesso": iso_utc(u.ultimo_acesso),
            })
        return lista

    def definir_ativo(self, alvo_id: int, ativo: bool, admin: UsuarioAutenticado) -> dict:
        if alvo_id == admin.id:
            raise OperacaoNaoPermitida("Você não pode alterar a sua própria conta por aqui")
        with sessao() as s:
            usuario = s.get(Usuario, alvo_id)
            if usuario is None or usuario.email.endswith(DOMINIO_ENCERRADAS):
                raise OperacaoNaoPermitida("Conta não encontrada")
            usuario.ativo = ativo
            if not ativo:
                s.execute(delete(Sessao).where(Sessao.usuario_id == alvo_id))
            s.commit()
            return {**_publico(usuario), "ativo": usuario.ativo}

    def definir_senha_temporaria(self, alvo_id: int, admin: UsuarioAutenticado) -> tuple[str, dict]:
        if alvo_id == admin.id:
            raise OperacaoNaoPermitida("Para trocar a sua senha, use Minha conta")
        with sessao() as s:
            usuario = s.get(Usuario, alvo_id)
            if usuario is None or usuario.email.endswith(DOMINIO_ENCERRADAS):
                raise OperacaoNaoPermitida("Conta não encontrada")
            if usuario.papel == ADMIN:
                raise OperacaoNaoPermitida("A senha de administradores é definida pelo comando criar-admin")
            senha = gerar_senha_temporaria()
            usuario.senha_hash = gerar_hash_senha(senha)
            usuario.trocar_senha = True
            s.execute(delete(Sessao).where(Sessao.usuario_id == alvo_id))
            s.commit()
            email = usuario.email
            conta = {**_publico(usuario), "ativo": usuario.ativo, "trocar_senha": True}
        self._limpar_falhas(email)
        return senha, conta

    def _verificar_bloqueio(self, email: str) -> None:
        limite = agora() - timedelta(minutes=BLOQUEIO_LOGIN_MINUTOS)
        with self._trava:
            recentes = [momento for momento in self._falhas.get(email, []) if momento > limite]
            self._falhas[email] = recentes
            if len(recentes) >= TENTATIVAS_LOGIN:
                restante = recentes[0] + timedelta(minutes=BLOQUEIO_LOGIN_MINUTOS) - agora()
                raise MuitasTentativas(max(1, round(restante.total_seconds() / 60)))

    def _registrar_falha(self, email: str) -> None:
        with self._trava:
            self._falhas.setdefault(email, []).append(agora())

    def _limpar_falhas(self, email: str) -> None:
        with self._trava:
            self._falhas.pop(email, None)
