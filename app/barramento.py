import threading
import uuid
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from app.eventos import Evento

Tratador = Callable[[Evento], None]


@dataclass(frozen=True)
class Envelope:
    evento: Evento
    id: str
    ja_entregue: tuple[str, ...] = ()


class Encaminhador(Protocol):
    def tem_destino(self, envelope: Envelope) -> bool: ...

    def enviar(self, envelope: Envelope) -> list[Envelope]: ...


class Barramento:
    def __init__(self) -> None:
        self._inscritos: dict[type[Evento], list[Tratador]] = defaultdict(list)
        self._fila: list[tuple[Envelope, bool]] = []
        self._em_entrega = False
        self._trava = threading.RLock()
        self.encaminhador: Encaminhador | None = None

    def inscrever(self, tipo: type[Evento], tratador: Tratador) -> None:
        if not isinstance(tipo, type) or not issubclass(tipo, Evento):
            raise TypeError("inscreva uma classe de evento")
        self._inscritos[tipo].append(tratador)

    def publicar(self, evento: Evento) -> None:
        if not isinstance(evento, Evento):
            raise TypeError("o barramento só publica eventos")
        saida = self._entregar(Envelope(evento, str(uuid.uuid4())), encaminhar=True)
        if saida:
            self._despachar(saida)

    def receber(self, envelope: Envelope) -> list[Envelope]:
        return self._entregar(envelope, encaminhar=False)

    def _entregar(self, envelope: Envelope, encaminhar: bool) -> list[Envelope]:
        with self._trava:
            self._fila.append((envelope, encaminhar))
            if self._em_entrega:
                return []
            self._em_entrega = True
            saida: list[Envelope] = []
            try:
                while self._fila:
                    atual, enviar = self._fila.pop(0)
                    for tratador in list(self._inscritos.get(type(atual.evento), [])):
                        tratador(atual.evento)
                    if enviar and self.encaminhador is not None and self.encaminhador.tem_destino(atual):
                        saida.append(atual)
            except Exception:
                self._fila.clear()
                raise
            finally:
                self._em_entrega = False
            return saida

    def _despachar(self, saida: list[Envelope]) -> None:
        pendentes = deque(saida)
        while pendentes:
            envelope = pendentes.popleft()
            for derivado in self.encaminhador.enviar(envelope):
                pendentes.extend(self._entregar(derivado, encaminhar=True))
