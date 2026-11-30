from datetime import timedelta

from sqlalchemy import select, update

from app.banco import agora, sessao
from app.modulos.passageiros.models import Passageiro
from app.modulos.reservas.models import Reserva
from tests.apoio import assentos, dados_cartao, dados_reserva, dados_voo

TODOS = ("passageiros", "voos", "reservas", "pagamentos", "notificacoes", "saga")
AMEX = "3782 822463 10005"


def _reserva(voo_id, assento="1A", nome="Ana Souza", documento="12345", email="ana@exemplo.com") -> dict:
    return {"voo_id": voo_id, "assento": assento, "passageiro": {"nome": nome, "documento": documento, "email": email}}


def _dois_voos(s) -> tuple[int, int]:
    admin = s.admin()
    primeiro = admin.post("/voos", json=dados_voo("EL100", assentos=("1A", "1B", "1C"))).json()["id"]
    segundo = admin.post("/voos", json=dados_voo("EL200")).json()["id"]
    return primeiro, segundo


def test_outra_conta_pode_reservar_para_o_mesmo_passageiro(sistema):
    s = sistema(*TODOS)
    voo, outro_voo = _dois_voos(s)

    pela_ana = s.cliente("ana@exemplo.com").post("/reservas", json=_reserva(voo))
    pelo_pai = s.cliente("pai@exemplo.com", "Carlos Souza").post(
        "/reservas", json=_reserva(outro_voo, nome="  ANA  SOÚZA ", email="pai@exemplo.com")
    )

    assert pela_ana.status_code == 201 and pelo_pai.status_code == 201, pelo_pai.text
    assert pela_ana.json()["passageiro_id"] == pelo_pai.json()["passageiro_id"]


def test_nome_diferente_para_o_mesmo_documento_e_recusado(sistema):
    s = sistema(*TODOS)
    voo, outro_voo = _dois_voos(s)
    s.cliente("ana@exemplo.com").post("/reservas", json=_reserva(voo))

    joao = s.cliente("joao@exemplo.com", "Joao Lima")
    resposta = joao.post("/reservas", json=_reserva(outro_voo, nome="Joao Lima", email="joao@exemplo.com"))

    assert resposta.status_code == 409
    assert resposta.json()["detail"] == (
        "O nome do passageiro não confere com o documento informado. Use o nome como está no documento."
    )
    assert "Ana" not in resposta.text
    assert joao.get("/reservas").json() == []
    assert assentos(joao, outro_voo)["1A"] == "LIVRE"


def test_mesmo_passageiro_nao_ocupa_dois_assentos_no_mesmo_voo(sistema):
    s = sistema(*TODOS)
    voo, _ = _dois_voos(s)
    ana = s.cliente("ana@exemplo.com")
    primeira = ana.post("/reservas", json=_reserva(voo, "1A")).json()

    repetida = ana.post("/reservas", json=_reserva(voo, "1B"))
    por_outra_conta = s.cliente("pai@exemplo.com", "Carlos Souza").post(
        "/reservas", json=_reserva(voo, "1C", email="pai@exemplo.com")
    )

    assert repetida.status_code == 409 and por_outra_conta.status_code == 409
    assert repetida.json()["detail"] == "Este passageiro já tem uma reserva ativa neste voo"
    assert assentos(ana, voo) == {"1A": "BLOQUEADO", "1B": "LIVRE", "1C": "LIVRE"}

    assert ana.post(f"/reservas/{primeira['id']}/cancelar").status_code == 200
    assert ana.post("/reservas", json=_reserva(voo, "1B")).status_code == 201


def test_reserva_confirmada_tambem_impede_outro_assento_no_voo(sistema):
    s = sistema(*TODOS)
    voo, _ = _dois_voos(s)
    ana = s.cliente("ana@exemplo.com")
    reserva = ana.post("/reservas", json=_reserva(voo, "1A")).json()
    assert ana.post(f"/pagamentos/{reserva['id']}", json=dados_cartao()).status_code == 200

    assert ana.post("/reservas", json=_reserva(voo, "1B")).status_code == 409


def test_reserva_pendente_vencida_nao_bloqueia_nova_reserva(sistema):
    s = sistema("passageiros", "voos", "reservas", "saga")
    voo, _ = _dois_voos(s)
    ana = s.cliente("ana@exemplo.com")
    reserva = ana.post("/reservas", json=_reserva(voo, "1A")).json()
    with sessao() as sessao_db:
        sessao_db.execute(update(Reserva).where(Reserva.id == reserva["id"]).values(criada_em=agora() - timedelta(minutes=16)))
        sessao_db.commit()

    assert ana.post("/reservas", json=_reserva(voo, "1B")).status_code == 201


def test_documento_com_ou_sem_pontuacao_e_o_mesmo_passageiro(sistema):
    s = sistema(*TODOS)
    voo, outro_voo = _dois_voos(s)
    ana = s.cliente("ana@exemplo.com")

    com_pontos = ana.post("/reservas", json=_reserva(voo, documento="123.456.789-09")).json()
    sem_pontos = ana.post("/reservas", json=_reserva(outro_voo, documento="12345678909")).json()
    mesmo_voo = ana.post("/reservas", json=_reserva(voo, "1B", documento="123456789-09"))

    assert com_pontos["passageiro_id"] == sem_pontos["passageiro_id"]
    assert mesmo_voo.status_code == 409
    with sessao() as sessao_db:
        assert sessao_db.scalars(select(Passageiro.documento)).all() == ["12345678909"]


def test_american_express_exige_codigo_de_4_digitos(sistema):
    s = sistema(*TODOS)
    voo, _ = _dois_voos(s)
    ana = s.cliente("ana@exemplo.com")
    reserva = ana.post("/reservas", json=dados_reserva(voo)).json()
    rota = f"/pagamentos/{reserva['id']}"

    tres_digitos = ana.post(rota, json=dados_cartao(AMEX, cvv="123"))
    assert tres_digitos.status_code == 422
    assert "Código de segurança inválido" in tres_digitos.text
    assert ana.post(rota, json=dados_cartao(AMEX, cvv="1234")).json()["status"] == "PAGO"
