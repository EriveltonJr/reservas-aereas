from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.banco import Base, agora

CLIENTE = "CLIENTE"
ADMIN = "ADMIN"


class Usuario(Base):
    __tablename__ = "contas_usuario"

    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    senha_hash: Mapped[str] = mapped_column(String(200))
    papel: Mapped[str] = mapped_column(String(10), default=CLIENTE)
    ativo: Mapped[bool] = mapped_column(default=True)
    trocar_senha: Mapped[bool] = mapped_column(default=False)
    telefone: Mapped[str | None] = mapped_column(String(20), default=None)
    data_nascimento: Mapped[date | None] = mapped_column(Date, default=None)
    documento: Mapped[str | None] = mapped_column(String(30), default=None)
    cidade: Mapped[str | None] = mapped_column(String(80), default=None)
    estado: Mapped[str | None] = mapped_column(String(40), default=None)
    pais: Mapped[str | None] = mapped_column(String(60), default=None)
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=agora)
    ultimo_acesso: Mapped[datetime | None] = mapped_column(DateTime, default=None)


class FotoPerfil(Base):
    __tablename__ = "contas_foto"

    usuario_id: Mapped[int] = mapped_column(ForeignKey("contas_usuario.id"), primary_key=True)
    tipo: Mapped[str] = mapped_column(String(20))
    conteudo: Mapped[bytes] = mapped_column(LargeBinary)
    atualizada_em: Mapped[datetime] = mapped_column(DateTime, default=agora)


class Sessao(Base):
    __tablename__ = "contas_sessao"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("contas_usuario.id"))
    criada_em: Mapped[datetime] = mapped_column(DateTime, default=agora)
    expira_em: Mapped[datetime] = mapped_column(DateTime)
