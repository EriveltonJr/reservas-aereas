from dataclasses import dataclass

from fastapi import Query

POR_PAGINA_PADRAO = 20
POR_PAGINA_MAXIMO = 100


@dataclass(frozen=True)
class Pagina:
    numero: int
    tamanho: int

    @property
    def deslocamento(self) -> int:
        return (self.numero - 1) * self.tamanho


def pagina_opcional(
    pagina: int | None = Query(default=None, ge=1),
    por_pagina: int = Query(default=POR_PAGINA_PADRAO, ge=1, le=POR_PAGINA_MAXIMO),
) -> Pagina | None:
    return Pagina(pagina, por_pagina) if pagina is not None else None


def recortar(consulta, pagina: Pagina | None, limite_padrao: int):
    if pagina is None:
        return consulta.limit(limite_padrao)
    return consulta.offset(pagina.deslocamento).limit(pagina.tamanho)


def pagina_de(itens: list, total: int, pagina: Pagina) -> dict:
    return {"itens": itens, "total": total, "pagina": pagina.numero, "por_pagina": pagina.tamanho}
