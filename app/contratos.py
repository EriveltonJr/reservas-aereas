import importlib
import pkgutil
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from fastapi import FastAPI
from sqlalchemy.engine import Engine

from app.barramento import Barramento

ORDEM_MODULOS = (
    "contas",
    "passageiros",
    "voos",
    "reservas",
    "pagamentos",
    "notificacoes",
    "saga",
)


class DadosPassageiroDivergentes(ValueError):
    pass


def normalizar_documento(documento: str) -> str:
    return re.sub(r"[\s.\-]", "", documento).upper()


def mesmo_nome(primeiro: str, segundo: str) -> bool:
    def comparavel(nome: str) -> str:
        sem_acento = "".join(c for c in unicodedata.normalize("NFKD", nome) if not unicodedata.combining(c))
        return " ".join(sem_acento.casefold().split())

    return comparavel(primeiro) == comparavel(segundo)


@dataclass(frozen=True)
class DadosPassageiro:
    nome: str
    documento: str
    email: str


class PassageirosContrato(Protocol):
    def criar_ou_validar(self, dados: DadosPassageiro) -> int: ...


class PassageiroFalso:
    def __init__(self) -> None:
        self._por_documento: dict[str, int] = {}

    def criar_ou_validar(self, dados: DadosPassageiro) -> int:
        documento = dados.documento.strip()
        if not documento:
            raise ValueError("documento do passageiro é obrigatório")
        if documento not in self._por_documento:
            self._por_documento[documento] = len(self._por_documento) + 1
        return self._por_documento[documento]


@dataclass(frozen=True)
class UsuarioAutenticado:
    id: int
    nome: str
    email: str
    papel: str

    @property
    def admin(self) -> bool:
        return self.papel == "ADMIN"


class AutenticacaoContrato(Protocol):
    def usuario_por_token(self, token: str) -> UsuarioAutenticado | None: ...


class PerfisContrato(Protocol):
    def obter(self, ids: list[int]) -> dict[int, dict]: ...

    def salvar(self, usuario_id: int, dados: dict) -> None: ...

    def apagar(self, usuario_id: int) -> None: ...

    def obter_foto(self, usuario_id: int) -> tuple[bytes, str] | None: ...

    def salvar_foto(self, usuario_id: int, conteudo: bytes, tipo: str) -> None: ...

    def remover_foto(self, usuario_id: int) -> None: ...


class Container:
    def __init__(self, engine: Engine, bus: Barramento, passageiros: PassageirosContrato) -> None:
        self.engine = engine
        self.bus = bus
        self.passageiros = passageiros
        self.autenticacao: AutenticacaoContrato | None = None
        self.perfis: PerfisContrato | None = None
        self.distribuido = False

    def registrar_passageiros(self, servico: PassageirosContrato) -> None:
        if not callable(getattr(servico, "criar_ou_validar", None)):
            raise TypeError("o serviço de passageiros deve implementar criar_ou_validar")
        self.passageiros = servico

    def registrar_autenticacao(self, servico: AutenticacaoContrato) -> None:
        if not callable(getattr(servico, "usuario_por_token", None)):
            raise TypeError("o serviço de autenticação deve implementar usuario_por_token")
        self.autenticacao = servico

    def registrar_perfis(self, servico: PerfisContrato) -> None:
        if not callable(getattr(servico, "obter", None)) or not callable(getattr(servico, "salvar_foto", None)):
            raise TypeError("o serviço de perfis deve implementar o contrato de perfis")
        self.perfis = servico


def aplicar_registro(modulo: object, app: FastAPI, bus: Barramento, container: Container) -> bool:
    registrar = getattr(modulo, "registrar", None)
    if not callable(registrar):
        return False
    registrar(app, bus, container)
    return True


def carregar_modulos(
    app: FastAPI,
    bus: Barramento,
    container: Container,
    nomes: Iterable[str] | None = None,
) -> list[str]:
    import app.modulos as pacote

    encontrados = {modulo.name for modulo in pkgutil.iter_modules(pacote.__path__)}
    if nomes is not None:
        encontrados &= set(nomes)
    ordem = [nome for nome in ORDEM_MODULOS if nome in encontrados]
    ordem.extend(sorted(encontrados - set(ordem)))

    carregados: list[str] = []
    for nome in ordem:
        modulo = importlib.import_module(f"app.modulos.{nome}")
        if aplicar_registro(modulo, app, bus, container):
            carregados.append(nome)
    return carregados
