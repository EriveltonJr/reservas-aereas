import json
import logging
import os
import random
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import asdict, fields, is_dataclass

import httpx
from pydantic import TypeAdapter, ValidationError

from app import eventos
from app.barramento import Envelope
from app.contratos import ORDEM_MODULOS
from app.eventos import Evento

log = logging.getLogger("elvoo.distribuido")

CABECALHO_CHAVE = "X-Chave-Interna"
TIMEOUT_CONEXAO_SEGUNDOS = 1.0
TIMEOUT_SEGUNDOS = 3.0
TENTATIVAS = 3
ESPERA_BASE_SEGUNDOS = 0.5
ESPERA_MAXIMA_SEGUNDOS = 2.0
DISJUNTOR_SEGUNDOS = 30.0
STATUS_RETENTAVEIS = {502, 503, 504}
MAXIMO_DEDUPLICACAO = 10_000

CONSUMIDORES: dict[type[Evento], frozenset[str]] = {
    eventos.ReservaCriada: frozenset({"voos", "pagamentos", "notificacoes"}),
    eventos.AssentoBloqueado: frozenset({"pagamentos"}),
    eventos.AssentoIndisponivel: frozenset({"saga"}),
    eventos.PagamentoAprovado: frozenset({"reservas"}),
    eventos.PagamentoRecusado: frozenset({"notificacoes"}),
    eventos.PagamentoEstornado: frozenset({"notificacoes"}),
    eventos.PrazoPagamentoExpirado: frozenset({"saga"}),
    eventos.ReservaConfirmada: frozenset({"notificacoes"}),
    eventos.CancelamentoSolicitado: frozenset({"saga"}),
    eventos.LiberarAssento: frozenset({"voos"}),
    eventos.CancelarReserva: frozenset({"reservas"}),
    eventos.ReservaCancelada: frozenset({"pagamentos", "notificacoes"}),
    eventos.VooCancelado: frozenset({"reservas"}),
}

REGISTRO_EVENTOS: dict[str, type[Evento]] = {
    classe.__name__: classe
    for classe in vars(eventos).values()
    if isinstance(classe, type) and issubclass(classe, Evento) and classe is not Evento and is_dataclass(classe)
}


class EventoInvalido(ValueError):
    pass


class FalhaDeComunicacao(Exception):
    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


def _itens(valor: str) -> list[str]:
    return [parte.strip() for parte in valor.split(",") if parte.strip()]


def modo_distribuido() -> bool:
    return os.getenv("RESERVAS_MODULOS") is not None


def ler_modulos() -> tuple[str, ...] | None:
    valor = os.getenv("RESERVAS_MODULOS")
    if valor is None:
        return None
    nomes = _itens(valor)
    desconhecidos = sorted(set(nomes) - set(ORDEM_MODULOS))
    if not nomes or desconhecidos:
        raise ValueError(f"RESERVAS_MODULOS inválido; use nomes entre: {', '.join(ORDEM_MODULOS)}")
    return tuple(nomes)


def ler_pares() -> dict[str, str]:
    pares: dict[str, str] = {}
    for item in _itens(os.getenv("RESERVAS_PARES", "")):
        nome, separador, url = (parte.strip() for parte in item.partition("="))
        if not separador or nome not in ORDEM_MODULOS or not url.startswith(("http://", "https://")):
            raise ValueError("RESERVAS_PARES inválido; use nome=url separados por vírgula")
        pares[nome] = url.rstrip("/")
    return pares


def servir_site() -> bool:
    return os.getenv("SERVIR_SITE") == "1"


def chave_interna() -> str:
    return os.getenv("RESERVAS_CHAVE_INTERNA", "")


def envelope_para_json(envelope: Envelope) -> dict:
    return {
        "event_id": envelope.id,
        "tipo": envelope.evento.nome,
        "dados": asdict(envelope.evento),
        "ja_entregue": list(envelope.ja_entregue),
    }


def evento_de_json(tipo: str, dados: dict) -> Evento:
    classe = REGISTRO_EVENTOS.get(tipo)
    if classe is None:
        raise EventoInvalido("tipo de evento desconhecido")
    extras = set(dados) - {campo.name for campo in fields(classe)}
    if extras:
        raise EventoInvalido("campos desconhecidos no evento")
    try:
        return TypeAdapter(classe).validate_json(json.dumps(dados), strict=True)
    except ValidationError as erro:
        raise EventoInvalido("dados do evento inválidos") from erro


def envelope_de_json(dados: dict) -> Envelope:
    ja_entregue = tuple(dados.get("ja_entregue") or ())
    if not set(ja_entregue) <= set(ORDEM_MODULOS):
        raise EventoInvalido("módulo desconhecido")
    return Envelope(evento_de_json(dados["tipo"], dados["dados"]), str(dados["event_id"]), ja_entregue)


def novo_cliente_http() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(TIMEOUT_SEGUNDOS, connect=TIMEOUT_CONEXAO_SEGUNDOS))


class Disjuntor:
    def __init__(self, segundos: float = DISJUNTOR_SEGUNDOS, relogio: Callable[[], float] = time.monotonic) -> None:
        self.segundos = segundos
        self.relogio = relogio
        self._abertos: dict[str, float] = {}
        self._trava = threading.Lock()

    def aberto(self, destino: str) -> bool:
        with self._trava:
            ate = self._abertos.get(destino)
            if ate is None:
                return False
            if self.relogio() >= ate:
                del self._abertos[destino]
                return False
            return True

    def falhou(self, destino: str) -> None:
        with self._trava:
            self._abertos[destino] = self.relogio() + self.segundos

    def funcionou(self, destino: str) -> None:
        with self._trava:
            self._abertos.pop(destino, None)


class CanalInterno:
    def __init__(
        self,
        http: httpx.Client | None = None,
        disjuntor: Disjuntor | None = None,
        dormir: Callable[[float], None] = time.sleep,
    ) -> None:
        self.http = http or novo_cliente_http()
        self.disjuntor = disjuntor or Disjuntor()
        self.dormir = dormir

    def postar(self, url: str, corpo: dict) -> httpx.Response:
        chave = chave_interna()
        if not chave:
            raise FalhaDeComunicacao("chave interna não configurada")
        endereco = httpx.URL(url)
        porta = endereco.port or (443 if endereco.scheme == "https" else 80)
        destino = f"{endereco.scheme}://{endereco.host}:{porta}"
        if self.disjuntor.aberto(destino):
            raise FalhaDeComunicacao("disjuntor aberto")
        status = ""
        for tentativa in range(TENTATIVAS):
            if tentativa:
                espera = min(ESPERA_MAXIMA_SEGUNDOS, ESPERA_BASE_SEGUNDOS * 2 ** (tentativa - 1))
                self.dormir(espera / 2 + random.uniform(0, espera / 2))
            try:
                resposta = self.http.post(url, json=corpo, headers={CABECALHO_CHAVE: chave})
            except httpx.TimeoutException:
                status = "tempo esgotado"
                continue
            except httpx.HTTPError:
                status = "falha de conexão"
                continue
            if resposta.status_code in STATUS_RETENTAVEIS:
                status = f"HTTP {resposta.status_code}"
                continue
            self.disjuntor.funcionou(destino)
            return resposta
        self.disjuntor.falhou(destino)
        raise FalhaDeComunicacao(status)


class EncaminhadorHTTP:
    def __init__(self, pares: dict[str, str], locais: Iterable[str], canal: CanalInterno) -> None:
        self.pares = dict(pares)
        self.locais = tuple(locais)
        self.canal = canal

    def destinos(self, envelope: Envelope) -> list[str]:
        consumidores = CONSUMIDORES.get(type(envelope.evento), frozenset())
        excluidos = set(self.locais) | set(envelope.ja_entregue)
        return [nome for nome in ORDEM_MODULOS if nome in consumidores and nome not in excluidos]

    def tem_destino(self, envelope: Envelope) -> bool:
        return bool(self.destinos(envelope))

    def enviar(self, envelope: Envelope) -> list[Envelope]:
        tipo = envelope.evento.nome
        por_url: dict[str, list[str]] = {}
        for nome in self.destinos(envelope):
            url = self.pares.get(nome)
            if url is None:
                log.warning("evento %s não entregue a %s: endereço não configurado", tipo, nome)
                continue
            por_url.setdefault(url, []).append(nome)

        corpo = envelope_para_json(envelope)
        derivados: list[Envelope] = []
        for url, nomes in por_url.items():
            destino = "+".join(nomes)
            try:
                resposta = self.canal.postar(f"{url}/interno/eventos", corpo)
            except FalhaDeComunicacao as falha:
                log.warning("evento %s não entregue a %s: %s", tipo, destino, falha.status)
                continue
            if resposta.status_code != 200:
                log.warning("evento %s não entregue a %s: HTTP %s", tipo, destino, resposta.status_code)
                continue
            try:
                derivados.extend(envelope_de_json(item) for item in resposta.json()["eventos"])
            except (ValueError, KeyError, TypeError):
                log.warning("evento %s: resposta inválida de %s", tipo, destino)
        return derivados


class Deduplicador:
    def __init__(self, maximo: int = MAXIMO_DEDUPLICACAO, espera_segundos: float = 30.0) -> None:
        self.maximo = maximo
        self.espera_segundos = espera_segundos
        self._feitos: OrderedDict[str, list] = OrderedDict()
        self._andamento: dict[str, threading.Event] = {}
        self._trava = threading.Lock()

    def executar(self, chave: str, processar: Callable[[], list]) -> list:
        while True:
            with self._trava:
                if chave in self._feitos:
                    self._feitos.move_to_end(chave)
                    return self._feitos[chave]
                em_andamento = self._andamento.get(chave)
                if em_andamento is None:
                    self._andamento[chave] = threading.Event()
                    break
            if not em_andamento.wait(self.espera_segundos):
                raise TimeoutError("evento ainda em processamento")
        try:
            resultado = processar()
        except BaseException:
            with self._trava:
                self._andamento.pop(chave).set()
            raise
        with self._trava:
            self._feitos[chave] = resultado
            while len(self._feitos) > self.maximo:
                self._feitos.popitem(last=False)
            self._andamento.pop(chave).set()
        return resultado
