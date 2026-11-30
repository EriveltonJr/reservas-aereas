import base64
import logging
from datetime import date

import httpx

from app.contratos import DadosPassageiro, DadosPassageiroDivergentes, UsuarioAutenticado
from app.distribuido import CanalInterno, FalhaDeComunicacao

log = logging.getLogger("elvoo.distribuido")

LOTE_PERFIS = 200
CAMPOS_PESSOAIS = ("telefone", "data_nascimento", "documento", "cidade", "estado", "pais")


class ServicoIndisponivel(Exception):
    pass


class _ClienteInterno:
    servico = ""

    def __init__(self, url: str, canal: CanalInterno) -> None:
        self.url = url.rstrip("/")
        self.canal = canal

    def _postar(self, caminho: str, corpo: dict, esperado: int = 200) -> httpx.Response:
        try:
            resposta = self.canal.postar(f"{self.url}{caminho}", corpo)
        except FalhaDeComunicacao as falha:
            log.warning("chamada a %s falhou: %s", self.servico, falha.status)
            raise ServicoIndisponivel from None
        if resposta.status_code != esperado:
            raise self._falhou(resposta)
        return resposta

    def _falhou(self, resposta: httpx.Response) -> ServicoIndisponivel:
        log.warning("chamada a %s falhou: HTTP %s", self.servico, resposta.status_code)
        return ServicoIndisponivel()


class AutenticacaoHTTP(_ClienteInterno):
    servico = "contas"

    def usuario_por_token(self, token: str) -> UsuarioAutenticado | None:
        resposta = self._postar("/interno/autenticacao/validar", {"token": token})
        try:
            dados = resposta.json()["usuario"]
            if dados is None:
                return None
            return UsuarioAutenticado(int(dados["id"]), str(dados["nome"]), str(dados["email"]), str(dados["papel"]))
        except (ValueError, KeyError, TypeError):
            raise self._falhou(resposta) from None


class PassageirosHTTP(_ClienteInterno):
    servico = "passageiros"

    def criar_ou_validar(self, dados: DadosPassageiro) -> int:
        corpo = {"nome": dados.nome, "documento": dados.documento, "email": dados.email}
        try:
            resposta = self.canal.postar(f"{self.url}/interno/passageiros", corpo)
        except FalhaDeComunicacao as falha:
            log.warning("chamada a %s falhou: %s", self.servico, falha.status)
            raise ServicoIndisponivel from None
        if resposta.status_code == 409:
            raise DadosPassageiroDivergentes
        if resposta.status_code == 422:
            raise ValueError("documento inválido")
        if resposta.status_code != 200:
            raise self._falhou(resposta)
        try:
            return int(resposta.json()["id"])
        except (ValueError, KeyError, TypeError):
            raise self._falhou(resposta) from None


class PerfisHTTP(_ClienteInterno):
    servico = "passageiros"

    def obter(self, ids: list[int]) -> dict[int, dict]:
        perfis: dict[int, dict] = {}
        for inicio in range(0, len(ids), LOTE_PERFIS):
            resposta = self._postar("/interno/perfis/obter", {"ids": ids[inicio:inicio + LOTE_PERFIS]})
            try:
                for chave, perfil in resposta.json()["perfis"].items():
                    nascimento = perfil["data_nascimento"]
                    perfis[int(chave)] = {
                        **{campo: perfil[campo] for campo in CAMPOS_PESSOAIS},
                        "data_nascimento": date.fromisoformat(nascimento) if nascimento else None,
                        "tem_foto": bool(perfil["tem_foto"]),
                    }
            except (ValueError, KeyError, TypeError, AttributeError):
                raise self._falhou(resposta) from None
        return perfis

    def salvar(self, usuario_id: int, dados: dict) -> None:
        corpo = {campo: valor.isoformat() if isinstance(valor, date) else valor for campo, valor in dados.items()}
        self._postar("/interno/perfis/salvar", {"usuario_id": usuario_id, **corpo}, esperado=204)

    def apagar(self, usuario_id: int) -> None:
        self._postar("/interno/perfis/apagar", {"usuario_id": usuario_id}, esperado=204)

    def obter_foto(self, usuario_id: int) -> tuple[bytes, str] | None:
        resposta = self._postar("/interno/fotos/obter", {"usuario_id": usuario_id})
        try:
            foto = resposta.json()["foto"]
            if foto is None:
                return None
            return base64.b64decode(foto["conteudo"], validate=True), str(foto["tipo"])
        except (ValueError, KeyError, TypeError):
            raise self._falhou(resposta) from None

    def salvar_foto(self, usuario_id: int, conteudo: bytes, tipo: str) -> None:
        corpo = {"usuario_id": usuario_id, "tipo": tipo, "conteudo": base64.b64encode(conteudo).decode()}
        self._postar("/interno/fotos/salvar", corpo, esperado=204)

    def remover_foto(self, usuario_id: int) -> None:
        self._postar("/interno/fotos/remover", {"usuario_id": usuario_id}, esperado=204)
