import argparse
import asyncio
import csv
import json
import os
import secrets
import statistics
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

CABECALHOS = {"X-Requested-With": "fetch"}
SENHA_USUARIOS = "Cg" + secrets.token_hex(8) + "9"
CARTAO = {"titular": "CARGA TESTE", "numero": "4242 4242 4242 4242", "validade": "12/35", "cvv": "123"}
LETRAS = "ABCDEF"


def assentos_do_voo() -> list[str]:
    return [f"{fila}{letra}" for fila in range(1, 51) for letra in LETRAS]


class Coletor:
    def __init__(self, inicio_medicao: float, fim_medicao: float):
        self.inicio = inicio_medicao
        self.fim = fim_medicao
        self.amostras: list[tuple[float, str, int, float]] = []

    def registrar(self, nome: str, status: int, ms: float, instante: float) -> None:
        if self.inicio <= instante <= self.fim:
            self.amostras.append((instante, nome, status, ms))


class Estoque:
    def __init__(self, base: str, codigo_rodada: str, admin_email: str, admin_senha: str):
        self.base = base
        self.codigo = codigo_rodada
        self.admin_email = admin_email
        self.admin_senha = admin_senha
        self.fila: list[tuple[int, str]] = []
        self.trava = asyncio.Lock()
        self.voos = 0
        self.admin: httpx.AsyncClient | None = None

    async def iniciar(self) -> None:
        self.admin = httpx.AsyncClient(base_url=self.base, headers=CABECALHOS, timeout=60)
        resposta = await self.admin.post("/auth/entrar", json={"email": self.admin_email, "senha": self.admin_senha})
        if resposta.status_code != 200:
            raise SystemExit(f"Login do administrador falhou: HTTP {resposta.status_code}")

    async def encerrar(self) -> None:
        if self.admin:
            await self.admin.aclose()

    async def _novo_voo(self) -> None:
        self.voos += 1
        partida = datetime.now(UTC) + timedelta(days=30)
        corpo = {
            "codigo": f"CG{self.codigo}{self.voos}",
            "origem": "Teresina",
            "destino": "Fortaleza",
            "preco": 300,
            "partida": partida.isoformat(),
            "chegada": (partida + timedelta(hours=1, minutes=10)).isoformat(),
            "assentos": assentos_do_voo(),
        }
        resposta = await self.admin.post("/voos", json=corpo)
        if resposta.status_code != 201:
            raise SystemExit(f"Falha ao criar voo de carga: HTTP {resposta.status_code}")
        voo_id = resposta.json()["id"]
        self.fila.extend((voo_id, a) for a in assentos_do_voo())

    async def preparar(self, voos: int) -> None:
        for _ in range(voos):
            await self._novo_voo()

    async def pegar(self) -> tuple[int, str]:
        async with self.trava:
            if not self.fila:
                await self._novo_voo()
            return self.fila.pop()


async def medir(cliente: httpx.AsyncClient, coletor: Coletor, nome: str, metodo: str, url: str, **kw) -> httpx.Response | None:
    inicio = time.perf_counter()
    instante = time.time()
    try:
        resposta = await cliente.request(metodo, url, **kw)
        status = resposta.status_code
    except httpx.HTTPError:
        resposta = None
        status = 0
    coletor.registrar(nome, status, (time.perf_counter() - inicio) * 1000, instante)
    return resposta


async def cenario_leitura(cliente, coletor, ctx) -> None:
    resposta = await medir(cliente, coletor, "GET /voos", "GET", "/voos")
    if resposta is not None and resposta.status_code == 200 and resposta.json():
        voo = resposta.json()[ctx["indice"] % len(resposta.json())]
        await medir(cliente, coletor, "GET /voos/{id}", "GET", f"/voos/{voo['id']}")


async def cenario_login(cliente, coletor, ctx) -> None:
    corpo = {"email": ctx["email"], "senha": SENHA_USUARIOS}
    await medir(cliente, coletor, "POST /auth/entrar", "POST", "/auth/entrar", json=corpo)
    await medir(cliente, coletor, "GET /auth/eu", "GET", "/auth/eu")
    await medir(cliente, coletor, "POST /auth/sair", "POST", "/auth/sair")


async def cenario_compra(cliente, coletor, ctx) -> None:
    await medir(cliente, coletor, "GET /voos", "GET", "/voos")
    voo_id, assento = await ctx["estoque"].pegar()
    await medir(cliente, coletor, "GET /voos/{id}", "GET", f"/voos/{voo_id}")
    ctx["contador"] += 1
    documento = f"{ctx['rodada']}{ctx['indice']:04d}{ctx['contador']:06d}"
    corpo = {
        "voo_id": voo_id,
        "assento": assento,
        "passageiro": {"nome": "Carga Teste", "documento": documento, "email": ctx["email"]},
    }
    reserva = await medir(cliente, coletor, "POST /reservas", "POST", "/reservas", json=corpo)
    if reserva is None or reserva.status_code != 201:
        return
    reserva_id = reserva.json()["id"]
    await medir(cliente, coletor, "POST /pagamentos/{id}", "POST", f"/pagamentos/{reserva_id}", json=CARTAO)
    await medir(cliente, coletor, "GET /reservas/{id}", "GET", f"/reservas/{reserva_id}")


CENARIOS = {"leitura": cenario_leitura, "login": cenario_login, "compra": cenario_compra}


async def preparar_usuario(base: str, email: str) -> httpx.AsyncClient:
    cliente = httpx.AsyncClient(
        base_url=base, headers=CABECALHOS, timeout=60, limits=httpx.Limits(max_connections=4, max_keepalive_connections=4)
    )
    corpo = {"nome": "Carga Teste", "email": email, "senha": SENHA_USUARIOS, "aceite_termos": True}
    resposta = await cliente.post("/auth/cadastro", json=corpo)
    if resposta.status_code not in (201, 409):
        raise SystemExit(f"Falha ao cadastrar usuário de carga: HTTP {resposta.status_code}")
    if resposta.status_code == 409:
        entrada = await cliente.post("/auth/entrar", json={"email": email, "senha": SENHA_USUARIOS})
        if entrada.status_code != 200:
            raise SystemExit("Falha ao entrar com usuário de carga existente")
    return cliente


async def usuario_virtual(cliente, coletor, funcao, ctx, fim: float, pausa: float) -> None:
    while time.time() < fim:
        try:
            await funcao(cliente, coletor, ctx)
        except Exception:
            coletor.registrar("erro-interno", 0, 0.0, time.time())
        if pausa:
            await asyncio.sleep(pausa)


def percentil(valores: list[float], p: float) -> float:
    if not valores:
        return float("nan")
    ordenado = sorted(valores)
    posicao = (len(ordenado) - 1) * p
    baixo = int(posicao)
    alto = min(baixo + 1, len(ordenado) - 1)
    return ordenado[baixo] + (ordenado[alto] - ordenado[baixo]) * (posicao - baixo)


def resumir(coletor: Coletor, duracao: float) -> dict:
    por_nome: dict[str, list[tuple[int, float]]] = {}
    for _, nome, status, ms in coletor.amostras:
        por_nome.setdefault(nome, []).append((status, ms))
    resultado = {}
    for nome, itens in sorted(por_nome.items()):
        tempos = [ms for _, ms in itens]
        erros = sum(1 for s, _ in itens if s == 0 or s >= 400)
        resultado[nome] = {
            "requisicoes": len(itens),
            "erros": erros,
            "taxa_erro_pct": round(100 * erros / len(itens), 3),
            "media_ms": round(statistics.fmean(tempos), 2),
            "p50_ms": round(percentil(tempos, 0.50), 2),
            "p95_ms": round(percentil(tempos, 0.95), 2),
            "p99_ms": round(percentil(tempos, 0.99), 2),
            "max_ms": round(max(tempos), 2),
        }
    todos = [ms for _, _, _, ms in coletor.amostras]
    erros = sum(1 for _, _, s, _ in coletor.amostras if s == 0 or s >= 400)
    total = len(coletor.amostras)
    resultado["TOTAL"] = {
        "requisicoes": total,
        "erros": erros,
        "taxa_erro_pct": round(100 * erros / total, 3) if total else 0.0,
        "vazao_req_s": round(total / duracao, 2) if duracao else 0.0,
        "media_ms": round(statistics.fmean(todos), 2) if todos else 0.0,
        "p50_ms": round(percentil(todos, 0.50), 2),
        "p95_ms": round(percentil(todos, 0.95), 2),
        "p99_ms": round(percentil(todos, 0.99), 2),
        "max_ms": round(max(todos), 2) if todos else 0.0,
    }
    return resultado


async def executar(args) -> int:
    base = args.url.rstrip("/")
    rodada = f"{int(time.time()) % 100000000:08d}"[-6:]
    estoque = None
    if args.cenario == "compra":
        email = os.environ.get("ELVOO_ADMIN_EMAIL")
        senha = os.environ.get("ELVOO_ADMIN_SENHA")
        if not email or not senha:
            print("Defina ELVOO_ADMIN_EMAIL e ELVOO_ADMIN_SENHA para o cenário compra.", file=sys.stderr)
            return 2
        estoque = Estoque(base, rodada, email, senha)
        await estoque.iniciar()
        await estoque.preparar(max(1, args.usuarios // 20))

    clientes = []
    for i in range(args.usuarios):
        clientes.append(await preparar_usuario(base, f"carga{rodada}-{args.usuarios}u{i}@teste.local"))

    inicio = time.time() + 1
    fim_total = inicio + args.aquecimento + args.duracao
    coletor = Coletor(inicio + args.aquecimento, fim_total)
    funcao = CENARIOS[args.cenario]
    tarefas = []
    for i, cliente in enumerate(clientes):
        ctx = {"indice": i, "email": f"carga{rodada}-{args.usuarios}u{i}@teste.local", "rodada": rodada, "contador": 0, "estoque": estoque}
        tarefas.append(usuario_virtual(cliente, coletor, funcao, ctx, fim_total, args.pausa / 1000))
    await asyncio.sleep(max(0, inicio - time.time()))
    await asyncio.gather(*tarefas)

    for cliente in clientes:
        await cliente.aclose()
    if estoque:
        await estoque.encerrar()

    resumo = resumir(coletor, args.duracao)
    saida = Path(args.saida)
    saida.mkdir(parents=True, exist_ok=True)
    base_nome = f"{args.rotulo}_{args.cenario}_{args.usuarios}u_r{args.repeticao}"
    with open(saida / f"{base_nome}.csv", "w", newline="") as f:
        escritor = csv.writer(f)
        escritor.writerow(["instante", "requisicao", "status", "ms"])
        escritor.writerows(coletor.amostras)
    meta = {
        "rotulo": args.rotulo,
        "cenario": args.cenario,
        "usuarios": args.usuarios,
        "repeticao": args.repeticao,
        "duracao_s": args.duracao,
        "aquecimento_s": args.aquecimento,
        "pausa_ms": args.pausa,
        "resumo": resumo,
    }
    with open(saida / f"{base_nome}.json", "w") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
    total = resumo["TOTAL"]
    print(
        f"{base_nome}: {total['requisicoes']} req, {total['vazao_req_s']} req/s, "
        f"p50 {total['p50_ms']} ms, p95 {total['p95_ms']} ms, p99 {total['p99_ms']} ms, erros {total['taxa_erro_pct']}%"
    )
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Gerador de carga do ELVoo")
    p.add_argument("--url", required=True)
    p.add_argument("--cenario", choices=sorted(CENARIOS), required=True)
    p.add_argument("--usuarios", type=int, required=True)
    p.add_argument("--duracao", type=int, default=60)
    p.add_argument("--aquecimento", type=int, default=10)
    p.add_argument("--pausa", type=int, default=0, help="pausa entre iterações, em ms")
    p.add_argument("--rotulo", required=True, help="etapa, por exemplo 3.2")
    p.add_argument("--repeticao", type=int, default=1)
    p.add_argument("--saida", default="resultados")
    return asyncio.run(executar(p.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
