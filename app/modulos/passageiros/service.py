from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.banco import sessao
from app.contratos import DadosPassageiro, DadosPassageiroDivergentes, mesmo_nome, normalizar_documento
from app.modulos.passageiros.models import Passageiro

class PassageiroService:
    def criar_ou_validar(self, dados: DadosPassageiro) -> int:
        documentos = normalizar_documento(dados.documento)

        if not documentos:
            raise ValueError("documento inválido")

        with sessao() as s:
            passageiro = s.scalar(select(Passageiro).where(Passageiro.documento == documentos))

            if passageiro:
                if not mesmo_nome(passageiro.nome, dados.nome):
                    raise DadosPassageiroDivergentes
                return passageiro.id

            passageiro = Passageiro(
                nome=dados.nome.strip(),
                documento=documentos,
                email=dados.email.strip().lower(),
            )

            s.add(passageiro)

            try:
                s.commit()
            except IntegrityError:
                s.rollback()

                passageiro = s.scalar(select(Passageiro).where(Passageiro.documento == documentos))

                if passageiro is None:
                    raise ValueError("Erro ao criar passageiro")

                if not mesmo_nome(passageiro.nome, dados.nome):
                    raise DadosPassageiroDivergentes
                return passageiro.id

            return passageiro.id