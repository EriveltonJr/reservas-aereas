import base64
import json
import logging
import uuid
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.banco import sessao
from app.clientes import AutenticacaoHTTP, PassageirosHTTP, PerfisHTTP
from app.contratos import ORDEM_MODULOS, DadosPassageiro, DadosPassageiroDivergentes, UsuarioAutenticado
from app.distribuido import (
    CABECALHO_CHAVE,
    CONSUMIDORES,
    REGISTRO_EVENTOS,
    CanalInterno,
    Deduplicador,
    Disjuntor,
    novo_cliente_http,
)
from app.eventos import AssentoBloqueado, AssentoIndisponivel, ReservaCriada
from app.main import criar_app
from app.modulos.contas.models import FotoPerfil, Usuario
from app.modulos.notificacoes.models import Notificacao
from app.modulos.pagamentos.models import Cobranca
from app.modulos.passageiros.models import Passageiro
from app.modulos.passageiros.perfil import FotoPassageiro, PerfilPassageiro
from app.modulos.reservas.models import Reserva
from app.modulos.reservas.service import ReservaService
from app.modulos.voos.models import Assento
from app.modulos.voos.service import VooService
from app.seguranca import COOKIE_SESSAO
from tests.apoio import CARTAO_APROVADO, dados_cartao, dados_reserva
from tests.conftest import CABECALHOS, SENHA

CHAVE = "chave-de-teste"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()
PERFIL = {
    "nome": "Ana Lima", "telefone": "+55 85 99999-0000", "data_nascimento": "1990-05-10",
    "documento": "AB123456", "cidade": "Fortaleza", "estado": "CE", "pais": "Brasil",
}


@pytest.fixture
def ambiente(monkeypatch):
    for nome in ("RESERVAS_MODULOS", "RESERVAS_PARES", "RESERVAS_CHAVE_INTERNA", "SERVIR_SITE"):
        monkeypatch.delenv(nome, raising=False)
    return monkeypatch


def _rotas(app) -> set[str]:
    return set(app.openapi()["paths"])


def test_sem_variavel_carrega_todos_os_modulos_e_serve_o_site(ambiente, tmp_path):
    app = criar_app(f"sqlite:///{tmp_path / 'a.db'}")
    rotas = _rotas(app)
    assert {"/auth/entrar", "/voos", "/reservas", "/notificacoes"} <= rotas
    assert TestClient(app).get("/").status_code == 200


def test_reservas_modulos_seleciona_os_modulos_do_processo(ambiente, tmp_path):
    ambiente.setenv("RESERVAS_MODULOS", "voos")
    app = criar_app(f"sqlite:///{tmp_path / 'a.db'}")
    rotas = _rotas(app)
    assert "/voos" in rotas
    assert not {"/auth/entrar", "/reservas", "/notificacoes"} & rotas
    cliente = TestClient(app)
    assert cliente.get("/voos").status_code == 200
    assert cliente.get("/reservas").status_code == 404


def test_modulo_desconhecido_impede_a_subida(ambiente, tmp_path):
    ambiente.setenv("RESERVAS_MODULOS", "voos,hotel")
    with pytest.raises(ValueError, match="RESERVAS_MODULOS"):
        criar_app(f"sqlite:///{tmp_path / 'a.db'}")


def test_pares_invalidos_impedem_a_subida(ambiente, tmp_path):
    ambiente.setenv("RESERVAS_MODULOS", "voos")
    ambiente.setenv("RESERVAS_PARES", "reservas=ftp://exemplo")
    with pytest.raises(ValueError, match="RESERVAS_PARES"):
        criar_app(f"sqlite:///{tmp_path / 'a.db'}")


def test_modo_distribuido_so_serve_o_site_com_servir_site(ambiente, tmp_path):
    ambiente.setenv("RESERVAS_MODULOS", "contas")
    sem_site = TestClient(criar_app(f"sqlite:///{tmp_path / 'a.db'}"))
    assert sem_site.get("/").status_code == 404
    assert sem_site.get("/static/app.js").status_code == 404

    ambiente.setenv("SERVIR_SITE", "1")
    com_site = TestClient(criar_app(f"sqlite:///{tmp_path / 'a.db'}"))
    assert com_site.get("/").status_code == 200
    assert com_site.get("/static/app.js").status_code == 200


class Rede:
    def __init__(self) -> None:
        self.apps: dict[str, TestClient] = {}
        self.chamadas: list[tuple[str, str]] = []
        self.esperas: list[float] = []
        self.fora: set[str] = set()
        self.perder_resposta: set[str] = set()
        self.http = httpx.Client(transport=httpx.MockTransport(self._tratar), timeout=3)

    def _tratar(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        tipo = json.loads(request.content).get("tipo", "") if request.url.path == "/interno/eventos" else request.url.path
        self.chamadas.append((host, tipo))
        if host in self.fora or host not in self.apps:
            raise httpx.ConnectError("conexão recusada", request=request)
        cabecalhos = {"content-type": "application/json"}
        if CABECALHO_CHAVE in request.headers:
            cabecalhos[CABECALHO_CHAVE] = request.headers[CABECALHO_CHAVE]
        resposta = self.apps[host].request(request.method, request.url.path, content=request.content, headers=cabecalhos)
        if host in self.perder_resposta:
            self.perder_resposta.discard(host)
            raise httpx.ReadTimeout("resposta perdida", request=request)
        return httpx.Response(resposta.status_code, content=resposta.content, headers={"content-type": "application/json"})

    def destinos(self, tipo: str) -> list[str]:
        return [host for host, enviado in self.chamadas if enviado == tipo]

    def eventos(self) -> list[tuple[str, str]]:
        return [(host, tipo) for host, tipo in self.chamadas if not tipo.startswith("/")]

    def canal(self) -> CanalInterno:
        return CanalInterno(self.http, dormir=self.esperas.append)


@pytest.fixture
def rede(ambiente, tmp_path):
    ambiente.setenv("RESERVAS_CHAVE_INTERNA", CHAVE)
    rede = Rede()
    pares = {nome: f"http://{nome}" for nome in ORDEM_MODULOS}
    url = f"sqlite:///{tmp_path / 'compartilhado.db'}"

    def montar(*nomes: str) -> dict:
        apps = {}
        for nome in nomes:
            apps[nome] = criar_app(url, (nome,), distribuido=True, pares=pares, http=rede.http)
            apps[nome].state.canal.dormir = rede.esperas.append
            rede.apps[nome] = TestClient(apps[nome])
        return apps

    rede.montar = montar
    return rede


def _voo(app, codigo: str = "EL100") -> int:
    partida = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=10)
    voo = VooService(app.state.bus).criar(
        codigo, "Fortaleza", "Recife", 500.0, ["1A", "1B"], partida, partida + timedelta(hours=1)
    )
    return voo["id"]


def _reservar(app, voo_id: int, assento: str = "1A", conta_id: int = 7, documento: str = "12345") -> dict:
    return ReservaService(app.state.bus, app.state.container).criar(
        voo_id, assento, "Ana Souza", documento, "ana@exemplo.com", conta_id
    )


def _envelope(evento, event_id: str | None = None) -> dict:
    return {"event_id": event_id or str(uuid.uuid4()), "tipo": evento.nome, "dados": asdict(evento), "ja_entregue": []}


def test_tabela_de_consumidores_confere_com_as_inscricoes(ambiente, tmp_path):
    app = criar_app(f"sqlite:///{tmp_path / 'a.db'}")
    inscritos = {
        tipo: frozenset(tratador.__self__.__class__.__module__.split(".")[2] for tratador in tratadores)
        for tipo, tratadores in app.state.bus._inscritos.items()
        if tratadores
    }
    assert inscritos == CONSUMIDORES


def test_registro_reconstroi_todos_os_eventos():
    assert set(REGISTRO_EVENTOS) == {tipo.__name__ for tipo in CONSUMIDORES}
    assert "VooCancelado" in REGISTRO_EVENTOS


def test_rotas_internas_sem_chave_configurada_respondem_503(ambiente, tmp_path):
    cliente = TestClient(criar_app(f"sqlite:///{tmp_path / 'a.db'}"))
    resposta = cliente.post(
        "/interno/eventos", json=_envelope(ReservaCriada(1, 1, "1A", 1)), headers={CABECALHO_CHAVE: "qualquer"}
    )
    assert resposta.status_code == 503


def test_rotas_internas_exigem_a_chave_certa(ambiente, tmp_path):
    ambiente.setenv("RESERVAS_CHAVE_INTERNA", CHAVE)
    app = criar_app(f"sqlite:///{tmp_path / 'a.db'}", ("notificacoes",))
    cliente = TestClient(app)
    corpo = _envelope(ReservaCriada(1, 1, "1A", 1, 7, "ABC234"))
    assert cliente.post("/interno/eventos", json=corpo).status_code == 401
    assert cliente.post("/interno/eventos", json=corpo, headers={CABECALHO_CHAVE: "errada"}).status_code == 403
    assert cliente.post("/interno/eventos", json=corpo, headers={CABECALHO_CHAVE: CHAVE}).status_code == 200
    assert not any(caminho.startswith("/interno") for caminho in app.openapi()["paths"])


@pytest.mark.parametrize("alteracao", [
    {"tipo": "EventoInventado"},
    {"dados": {"reserva_id": 1, "voo_id": 1, "assento": "1A", "passageiro_id": 1, "documento": "123"}},
    {"dados": {"reserva_id": "um", "voo_id": 1, "assento": "1A", "passageiro_id": 1}},
    {"event_id": "nao-e-uuid"},
    {"ja_entregue": ["hotel"]},
    {"extra": True},
])
def test_rota_de_eventos_rejeita_envelope_invalido(ambiente, tmp_path, alteracao):
    ambiente.setenv("RESERVAS_CHAVE_INTERNA", CHAVE)
    cliente = TestClient(criar_app(f"sqlite:///{tmp_path / 'a.db'}", ("notificacoes",)))
    corpo = {**_envelope(ReservaCriada(1, 1, "1A", 1)), **alteracao}
    assert cliente.post("/interno/eventos", json=corpo, headers={CABECALHO_CHAVE: CHAVE}).status_code == 422


def test_rota_de_eventos_limita_o_tamanho_do_corpo(ambiente, tmp_path):
    ambiente.setenv("RESERVAS_CHAVE_INTERNA", CHAVE)
    cliente = TestClient(criar_app(f"sqlite:///{tmp_path / 'a.db'}", ("notificacoes",)))
    corpo = _envelope(ReservaCriada(1, 1, "1A", 1, 7, "X" * 70_000))
    assert cliente.post("/interno/eventos", json=corpo, headers={CABECALHO_CHAVE: CHAVE}).status_code == 413


def test_quem_origina_coordena_a_ordem_dos_eventos(rede):
    apps = rede.montar("reservas", "passageiros", "voos", "pagamentos", "notificacoes", "saga")
    voo_id = _voo(apps["voos"])
    reserva = _reservar(apps["reservas"], voo_id)

    assert rede.eventos()[:4] == [
        ("voos", "ReservaCriada"), ("pagamentos", "ReservaCriada"),
        ("notificacoes", "ReservaCriada"), ("pagamentos", "AssentoBloqueado"),
    ]
    with sessao() as s:
        cobranca = s.scalar(select(Cobranca).where(Cobranca.reserva_id == reserva["id"]))
        assert (cobranca.conta_id, cobranca.status, cobranca.valor) == (7, "AGUARDANDO", 500.0)
        assert s.scalar(select(Assento.status).where(Assento.numero == "1A")) == "BLOQUEADO"


def test_compensacao_atravessa_os_processos(rede):
    apps = rede.montar("reservas", "passageiros", "voos", "pagamentos", "notificacoes", "saga")
    voo_id = _voo(apps["voos"])
    primeira = _reservar(apps["reservas"], voo_id)
    segunda = _reservar(apps["reservas"], voo_id, conta_id=8, documento="67890")

    assert rede.destinos("AssentoIndisponivel") == ["saga"]
    assert rede.destinos("CancelarReserva") == []
    with sessao() as s:
        assert s.get(Reserva, segunda["id"]).status == "CANCELADA"
        assert s.get(Reserva, primeira["id"]).status == "PENDENTE"
        assert s.scalar(select(Assento.reserva_id).where(Assento.numero == "1A")) == primeira["id"]


def test_vizinho_fora_do_ar_nao_derruba_a_requisicao(rede, caplog):
    apps = rede.montar("reservas", "passageiros", "voos", "pagamentos")
    rede.fora.add("pagamentos")
    voo_id = _voo(apps["voos"])
    with caplog.at_level(logging.WARNING, logger="elvoo.distribuido"):
        reserva = _reservar(apps["reservas"], voo_id)

    assert reserva["status"] == "PENDENTE"
    assert rede.destinos("ReservaCriada").count("pagamentos") == 3
    assert rede.destinos("AssentoBloqueado").count("pagamentos") == 0
    assert 0.25 <= rede.esperas[0] <= 0.5 and 0.5 <= rede.esperas[1] <= 1.0
    assert "evento ReservaCriada não entregue a pagamentos: falha de conexão" in caplog.text
    assert "evento AssentoBloqueado não entregue a pagamentos: disjuntor aberto" in caplog.text
    assert "evento ReservaCriada não entregue a notificacoes: falha de conexão" in caplog.text
    for sigilo in (CHAVE, "ana@exemplo.com", "12345", "http://"):
        assert sigilo not in caplog.text


def test_retentativa_apos_resposta_perdida_nao_duplica(rede):
    apps = rede.montar("reservas", "passageiros", "voos", "pagamentos", "notificacoes")
    rede.perder_resposta.update({"voos", "pagamentos", "notificacoes"})
    voo_id = _voo(apps["voos"])
    reserva = _reservar(apps["reservas"], voo_id)

    assert rede.destinos("ReservaCriada").count("voos") == 2
    with sessao() as s:
        assert s.get(Reserva, reserva["id"]).status == "PENDENTE"
        cobrancas = s.scalars(select(Cobranca).where(Cobranca.reserva_id == reserva["id"])).all()
        assert [(c.status, c.conta_id) for c in cobrancas] == [("AGUARDANDO", 7)]
        assert len(s.scalars(select(Notificacao).where(Notificacao.conta_id == 7)).all()) == 1


def test_evento_entregue_duas_vezes_e_processado_uma_vez(rede):
    apps = rede.montar("voos", "pagamentos", "notificacoes")
    voo_id = _voo(apps["voos"])
    corpo = _envelope(ReservaCriada(1, voo_id, "1A", 1, 7, "ABC234"))
    cabecalho = {CABECALHO_CHAVE: CHAVE}

    respostas = [rede.apps["voos"].post("/interno/eventos", json=corpo, headers=cabecalho).json() for _ in range(2)]
    for nome in ("pagamentos", "notificacoes"):
        for _ in range(2):
            assert rede.apps[nome].post("/interno/eventos", json=corpo, headers=cabecalho).status_code == 200

    assert respostas[0] == respostas[1]
    assert [e["tipo"] for e in respostas[0]["eventos"]] == ["AssentoBloqueado"]
    assert respostas[0]["eventos"][0]["ja_entregue"] == ["voos"]
    with sessao() as s:
        assert len(s.scalars(select(Cobranca).where(Cobranca.reserva_id == 1)).all()) == 1
        assert len(s.scalars(select(Notificacao).where(Notificacao.conta_id == 7)).all()) == 1


def test_bloquear_assento_e_idempotente_para_a_mesma_reserva(ambiente, tmp_path):
    app = criar_app(f"sqlite:///{tmp_path / 'a.db'}", ("voos",))
    bus = app.state.bus
    publicados = []
    bus.inscrever(AssentoBloqueado, publicados.append)
    bus.inscrever(AssentoIndisponivel, publicados.append)
    voos = VooService(bus)
    voo_id = _voo(app)

    voos.bloquear_assento(ReservaCriada(1, voo_id, "1A", 1, 7))
    voos.bloquear_assento(ReservaCriada(1, voo_id, "1A", 1, 7))
    voos.bloquear_assento(ReservaCriada(2, voo_id, "1A", 2, 8))

    assert [type(evento).__name__ for evento in publicados] == [
        "AssentoBloqueado", "AssentoBloqueado", "AssentoIndisponivel",
    ]
    assert publicados[2].motivo == "Assento já ocupado"
    with sessao() as s:
        assert s.scalar(select(Assento.reserva_id).where(Assento.numero == "1A")) == 1


def test_deduplicador_tem_tamanho_maximo():
    deduplicador = Deduplicador(maximo=2)
    chamadas = []
    for chave in ("a", "b", "c", "a"):
        deduplicador.executar(chave, lambda chave=chave: chamadas.append(chave) or [chave])
    assert chamadas == ["a", "b", "c", "a"]
    assert deduplicador.executar("c", lambda: ["outra"]) == ["c"]


def test_cliente_http_tem_limite_de_conexao_de_1s_e_leitura_de_3s():
    tempo = novo_cliente_http().timeout
    assert (tempo.connect, tempo.read) == (1.0, 3.0)


def test_disjuntor_pula_destino_que_falhou_e_volta_a_tentar_depois(rede):
    apps = rede.montar("reservas", "passageiros", "voos", "pagamentos")
    relogio = [1000.0]
    apps["reservas"].state.canal.disjuntor.relogio = lambda: relogio[0]
    apps["voos"].state.canal.disjuntor.relogio = lambda: relogio[0]
    rede.fora.add("pagamentos")
    voo_id = _voo(apps["voos"])

    _reservar(apps["reservas"], voo_id, "1A")
    assert rede.destinos("ReservaCriada").count("pagamentos") == 3
    _reservar(apps["reservas"], voo_id, "1B", documento="67890")
    assert rede.destinos("ReservaCriada").count("pagamentos") == 3

    relogio[0] += 31
    rede.fora.discard("pagamentos")
    outro_voo = _voo(apps["voos"], "EL200")
    terceira = _reservar(apps["reservas"], outro_voo, "1A")
    assert rede.destinos("ReservaCriada").count("pagamentos") == 4
    with sessao() as s:
        cobranca = s.scalar(select(Cobranca).where(Cobranca.reserva_id == terceira["id"]))
        assert (cobranca.status, cobranca.conta_id) == ("AGUARDANDO", 7)


def test_disjuntor_isolado():
    agora = [0.0]
    disjuntor = Disjuntor(segundos=30, relogio=lambda: agora[0])
    assert not disjuntor.aberto("http://b:8005")
    disjuntor.falhou("http://b:8005")
    assert disjuntor.aberto("http://b:8005") and not disjuntor.aberto("http://b:8006")
    agora[0] = 29.9
    assert disjuntor.aberto("http://b:8005")
    agora[0] = 30.0
    assert not disjuntor.aberto("http://b:8005")
    disjuntor.falhou("http://b:8005")
    disjuntor.funcionou("http://b:8005")
    assert not disjuntor.aberto("http://b:8005")


def _sessao_de_cliente(rede, email: str = "ana@exemplo.com") -> str:
    cadastro = {"nome": "Ana Souza", "email": email, "senha": SENHA, "aceite_termos": True}
    resposta = rede.apps["contas"].post("/auth/cadastro", json=cadastro, headers=CABECALHOS)
    assert resposta.status_code == 201, resposta.text
    return resposta.cookies[COOKIE_SESSAO]


def _sessao_de_admin(rede, apps) -> str:
    apps["contas"].state.container.autenticacao.criar_admin("Administrador", "admin@elvoo.com", SENHA)
    resposta = rede.apps["contas"].post(
        "/auth/entrar", json={"email": "admin@elvoo.com", "senha": SENHA}, headers=CABECALHOS
    )
    return resposta.cookies[COOKIE_SESSAO]


def _navegador(rede, nome: str, token: str) -> TestClient:
    cliente = TestClient(rede.apps[nome].app, headers=CABECALHOS)
    cliente.cookies.set(COOKIE_SESSAO, token)
    return cliente


def test_cliente_de_autenticacao_segue_o_contrato_de_contas(rede):
    apps = rede.montar("contas")
    token = _sessao_de_cliente(rede)
    cliente = AutenticacaoHTTP("http://contas", rede.canal())

    local = apps["contas"].state.container.autenticacao.usuario_por_token(token)
    remoto = cliente.usuario_por_token(token)
    assert isinstance(remoto, UsuarioAutenticado)
    assert remoto == local
    assert cliente.usuario_por_token("token-que-nao-existe") is None


def test_cliente_de_passageiros_segue_o_contrato(rede):
    rede.montar("passageiros")
    cliente = PassageirosHTTP("http://passageiros", rede.canal())
    primeiro = cliente.criar_ou_validar(DadosPassageiro("Ana Souza", "12345", "ana@exemplo.com"))
    assert cliente.criar_ou_validar(DadosPassageiro("Ana Souza", "12345", "ana@exemplo.com")) == primeiro
    assert cliente.criar_ou_validar(DadosPassageiro("Bruno Lima", "67890", "bruno@exemplo.com")) != primeiro
    with pytest.raises(ValueError):
        cliente.criar_ou_validar(DadosPassageiro("Sem Documento", "   ", "x@exemplo.com"))
    with pytest.raises(DadosPassageiroDivergentes):
        cliente.criar_ou_validar(DadosPassageiro("Outra Pessoa", "123-45", "x@exemplo.com"))
    assert cliente.criar_ou_validar(DadosPassageiro("ANA SOUZA", "1.2345", "ana@exemplo.com")) == primeiro


def test_cliente_de_perfis_segue_o_contrato_local(rede):
    apps = rede.montar("passageiros")
    local = apps["passageiros"].state.container.perfis
    remoto = PerfisHTTP("http://passageiros", rede.canal())

    remoto.salvar(5, {"telefone": "+55 85 98888-0000", "data_nascimento": date(1990, 5, 10), "cidade": "Recife"})
    remoto.salvar_foto(5, PNG, "image/png")
    assert remoto.obter([5, 6]) == local.obter([5, 6])
    assert remoto.obter([5])[5]["data_nascimento"] == date(1990, 5, 10)
    assert remoto.obter([5])[5]["tem_foto"] is True
    assert remoto.obter_foto(5) == (PNG, "image/png")
    remoto.remover_foto(5)
    assert remoto.obter_foto(5) is None
    remoto.apagar(5)
    assert remoto.obter([5]) == {}


def test_cliente_de_perfis_divide_lotes_de_200(rede):
    rede.montar("passageiros")
    remoto = PerfisHTTP("http://passageiros", rede.canal())
    assert remoto.obter(list(range(1, 451))) == {}
    assert rede.destinos("/interno/perfis/obter") == ["passageiros"] * 3


def test_rotas_internas_dos_modulos_exigem_chave(rede):
    rede.montar("contas", "passageiros")
    contas, passageiros = rede.apps["contas"], rede.apps["passageiros"]
    chave = {CABECALHO_CHAVE: CHAVE}
    assert contas.post("/interno/autenticacao/validar", json={"token": "x"}).status_code == 401
    assert contas.post("/interno/autenticacao/validar", json={"token": "x"},
                       headers={CABECALHO_CHAVE: "errada"}).status_code == 403
    corpo = {"nome": "Ana", "documento": "12345", "email": "ana@exemplo.com"}
    assert passageiros.post("/interno/passageiros", json=corpo).status_code == 401
    assert passageiros.post("/interno/perfis/obter", json={"ids": [1]}).status_code == 401
    assert passageiros.post("/interno/passageiros", json={**corpo, "cartao": "4242"}, headers=chave).status_code == 422
    for app in (contas.app, passageiros.app):
        assert not any(caminho.startswith("/interno") for caminho in app.openapi()["paths"])


def test_rotas_internas_de_perfil_validam_limites(rede):
    rede.montar("passageiros")
    passageiros = rede.apps["passageiros"]
    chave = {CABECALHO_CHAVE: CHAVE}
    assert passageiros.post("/interno/perfis/obter", json={"ids": list(range(200))}, headers=chave).status_code == 200
    assert passageiros.post("/interno/perfis/obter", json={"ids": list(range(201))}, headers=chave).status_code == 422

    def foto(conteudo: bytes, tipo: str = "image/png") -> int:
        corpo = {"usuario_id": 1, "tipo": tipo, "conteudo": base64.b64encode(conteudo).decode()}
        return passageiros.post("/interno/fotos/salvar", json=corpo, headers=chave).status_code

    assert foto(PNG) == 204
    assert foto(b"GIF89a" + b"\x00" * 64) == 422
    assert foto(PNG, "image/jpeg") == 422
    assert foto(PNG, "image/gif") == 422
    assert foto(PNG + b"\x00" * (300 * 1024)) == 422
    assert foto(PNG + b"\x00" * (600 * 1024)) == 413


def test_reservas_sem_passageiros_nao_sobe_no_modo_distribuido(ambiente, tmp_path):
    with pytest.raises(RuntimeError, match="passageiros"):
        criar_app(f"sqlite:///{tmp_path / 'a.db'}", ("reservas",), distribuido=True, pares={})


def test_perfil_e_foto_ficam_no_provedor_b_com_a_mesma_resposta(rede):
    apps = rede.montar("contas", "passageiros")
    navegador = _navegador(rede, "contas", _sessao_de_cliente(rede))

    resposta = navegador.patch("/auth/eu", json=PERFIL)
    assert resposta.status_code == 200, resposta.text
    perfil = navegador.get("/auth/eu").json()
    assert {campo: perfil[campo] for campo in PERFIL} == PERFIL
    assert set(perfil) == {
        "id", "nome", "email", "papel", "telefone", "data_nascimento", "documento", "cidade",
        "estado", "pais", "tem_foto", "trocar_senha", "criado_em",
    }
    assert navegador.put("/auth/eu/foto", json={"imagem": PNG_URL}).status_code == 204
    assert navegador.get("/auth/eu").json()["tem_foto"] is True
    foto = navegador.get("/auth/eu/foto")
    assert (foto.status_code, foto.content, foto.headers["content-type"]) == (200, PNG, "image/png")

    with sessao() as s:
        usuario = s.scalar(select(Usuario).where(Usuario.email == "ana@exemplo.com"))
        assert (usuario.telefone, usuario.documento, usuario.cidade, usuario.data_nascimento) == (None,) * 4
        assert s.get(FotoPerfil, usuario.id) is None
        assert s.get(PerfilPassageiro, usuario.id).documento == "AB123456"
        assert s.get(FotoPassageiro, usuario.id).conteudo == PNG

    clientes = _navegador(rede, "contas", _sessao_de_admin(rede, apps)).get("/usuarios").json()
    ana = next(c for c in clientes if c["email"] == "ana@exemplo.com")
    assert (ana["cidade"], ana["telefone"], ana["estado"]) == ("Fortaleza", "+55 85 99999-0000", "CE")

    assert navegador.delete("/auth/eu/foto").status_code == 204
    assert navegador.get("/auth/eu/foto").status_code == 404


def test_encerrar_conta_apaga_o_perfil_no_provedor_b(rede):
    rede.montar("contas", "passageiros")
    navegador = _navegador(rede, "contas", _sessao_de_cliente(rede))
    navegador.patch("/auth/eu", json=PERFIL)
    navegador.put("/auth/eu/foto", json={"imagem": PNG_URL})
    with sessao() as s:
        usuario_id = s.scalar(select(Usuario.id).where(Usuario.email == "ana@exemplo.com"))

    assert navegador.post("/auth/encerrar-conta", json={"senha": SENHA}).status_code == 204
    with sessao() as s:
        assert s.get(PerfilPassageiro, usuario_id) is None
        assert s.get(FotoPassageiro, usuario_id) is None
        assert s.get(Usuario, usuario_id).ativo is False


def test_passageiros_fora_do_ar_perfil_responde_503_e_lista_vem_sem_dados_pessoais(rede, caplog):
    apps = rede.montar("contas", "passageiros")
    token = _sessao_de_cliente(rede)
    navegador = _navegador(rede, "contas", token)
    navegador.patch("/auth/eu", json=PERFIL)
    admin = _navegador(rede, "contas", _sessao_de_admin(rede, apps))
    rede.fora.add("passageiros")

    with caplog.at_level(logging.WARNING, logger="elvoo.distribuido"):
        assert navegador.patch("/auth/eu", json=PERFIL).status_code == 503
        assert navegador.get("/auth/eu/foto").status_code == 503
        assert navegador.put("/auth/eu/foto", json={"imagem": PNG_URL}).status_code == 503
        assert navegador.delete("/auth/eu/foto").status_code == 503
        assert navegador.post("/auth/encerrar-conta", json={"senha": SENHA}).status_code == 503
        clientes = admin.get("/usuarios")

    assert clientes.status_code == 200
    ana = next(c for c in clientes.json() if c["email"] == "ana@exemplo.com")
    assert (ana["cidade"], ana["telefone"], ana["estado"]) == (None, None, None)
    with sessao() as s:
        assert s.scalar(select(Usuario.ativo).where(Usuario.email == "ana@exemplo.com")) is True
    for sigilo in ("AB123456", "99999-0000", "ana@exemplo.com", token, base64.b64encode(PNG).decode()):
        assert sigilo not in caplog.text
    assert navegador.post("/auth/sair").status_code == 204


def test_passageiros_fora_do_ar_nao_derruba_login_nem_sessao(rede):
    rede.montar("contas", "passageiros")
    navegador = _navegador(rede, "contas", _sessao_de_cliente(rede))
    navegador.patch("/auth/eu", json=PERFIL)
    navegador.put("/auth/eu/foto", json={"imagem": PNG_URL})
    rede.fora.add("passageiros")

    novo = TestClient(rede.apps["contas"].app, headers=CABECALHOS)
    entrada = novo.post("/auth/entrar", json={"email": "ana@exemplo.com", "senha": SENHA})
    assert entrada.status_code == 200, entrada.text

    for cliente in (novo, navegador):
        for _ in range(2):
            eu = cliente.get("/auth/eu")
            assert eu.status_code == 200, eu.text
            dados = eu.json()
            assert (dados["nome"], dados["email"], dados["papel"]) == ("Ana Lima", "ana@exemplo.com", "CLIENTE")
            assert dados["trocar_senha"] is False and dados["criado_em"]
            assert dados["tem_foto"] is False
            for campo in ("telefone", "data_nascimento", "documento", "cidade", "estado", "pais"):
                assert dados[campo] is None
    assert novo.get("/auth/eu/foto").status_code == 503

    rede.fora.discard("passageiros")
    rede.apps["contas"].app.state.canal.disjuntor.funcionou("http://passageiros:80")
    volta = novo.get("/auth/eu").json()
    assert (volta["documento"], volta["cidade"], volta["tem_foto"]) == ("AB123456", "Fortaleza", True)


def test_fluxo_completo_com_um_processo_por_modulo(rede):
    rede.montar(*ORDEM_MODULOS)
    token = _sessao_de_cliente(rede)
    voo_id = _voo(rede.apps["voos"].app)

    reservas = _navegador(rede, "reservas", token)
    criada = reservas.post("/reservas", json=dados_reserva(voo_id))
    assert criada.status_code == 201, criada.text
    reserva_id = criada.json()["id"]

    pagamentos = _navegador(rede, "pagamentos", token)
    pago = pagamentos.post(f"/pagamentos/{reserva_id}", json=dados_cartao(CARTAO_APROVADO))
    assert pago.status_code == 200, pago.text

    assert reservas.get(f"/reservas/{reserva_id}").json()["status"] == "CONFIRMADA"
    titulos = [n["titulo"] for n in _navegador(rede, "notificacoes", token).get("/notificacoes").json()["itens"]]
    assert any("confirmada" in titulo for titulo in titulos)
    with sessao() as s:
        assert s.get(Passageiro, criada.json()["passageiro_id"]).documento == "12345"


def test_contas_fora_do_ar_responde_503_e_nao_401(rede):
    rede.montar("contas", "reservas", "passageiros", "voos")
    token = _sessao_de_cliente(rede)
    rede.fora.add("contas")
    resposta = _navegador(rede, "reservas", token).get("/reservas")
    assert resposta.status_code == 503
    assert "indisponível" in resposta.json()["detail"]


def test_passageiros_fora_do_ar_responde_503_sem_criar_reserva(rede):
    rede.montar("contas", "reservas", "passageiros", "voos")
    token = _sessao_de_cliente(rede)
    voo_id = _voo(rede.apps["voos"].app)
    rede.fora.add("passageiros")
    resposta = _navegador(rede, "reservas", token).post("/reservas", json=dados_reserva(voo_id))
    assert resposta.status_code == 503
    with sessao() as s:
        assert s.scalars(select(Reserva)).all() == []
