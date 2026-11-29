from sqlalchemy import delete, select

from app.banco import agora, sessao
from app.modulos.contas.models import FotoPerfil, Usuario

CAMPOS_PESSOAIS = ("telefone", "data_nascimento", "documento", "cidade", "estado", "pais")


def perfil_vazio() -> dict:
    return {**dict.fromkeys(CAMPOS_PESSOAIS), "tem_foto": False}


class PerfisLocais:
    def obter(self, ids: list[int]) -> dict[int, dict]:
        if not ids:
            return {}
        with sessao() as s:
            usuarios = s.scalars(select(Usuario).where(Usuario.id.in_(ids))).all()
            fotos = set(s.scalars(select(FotoPerfil.usuario_id).where(FotoPerfil.usuario_id.in_(ids))))
            return {
                u.id: {**{campo: getattr(u, campo) for campo in CAMPOS_PESSOAIS}, "tem_foto": u.id in fotos}
                for u in usuarios
            }

    def salvar(self, usuario_id: int, dados: dict) -> None:
        with sessao() as s:
            usuario = s.get(Usuario, usuario_id)
            for campo in CAMPOS_PESSOAIS:
                if campo in dados:
                    setattr(usuario, campo, dados[campo])
            s.commit()

    def apagar(self, usuario_id: int) -> None:
        self.salvar(usuario_id, dict.fromkeys(CAMPOS_PESSOAIS))
        self.remover_foto(usuario_id)

    def obter_foto(self, usuario_id: int) -> tuple[bytes, str] | None:
        with sessao() as s:
            foto = s.get(FotoPerfil, usuario_id)
            return (foto.conteudo, foto.tipo) if foto else None

    def salvar_foto(self, usuario_id: int, conteudo: bytes, tipo: str) -> None:
        with sessao() as s:
            foto = s.get(FotoPerfil, usuario_id) or FotoPerfil(usuario_id=usuario_id)
            foto.tipo, foto.conteudo, foto.atualizada_em = tipo, conteudo, agora()
            s.add(foto)
            s.commit()

    def remover_foto(self, usuario_id: int) -> None:
        with sessao() as s:
            s.execute(delete(FotoPerfil).where(FotoPerfil.usuario_id == usuario_id))
            s.commit()
