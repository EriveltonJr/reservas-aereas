import base64

from sqlalchemy import select

from app.banco import sessao
from app.modulos.contas.models import Usuario
from tests.apoio import dados_cartao, dados_reserva, dados_voo
from tests.conftest import SENHA

EMAIL = "ana@exemplo.com"
TODOS = ("passageiros", "voos", "reservas", "pagamentos", "notificacoes", "saga")
PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 200).decode()


def test_perfil_com_dados_opcionais(sistema):
    cliente = sistema().cliente()

    perfil = cliente.patch("/auth/eu", json={
        "nome": " Ana  Maria Souza ", "telefone": "+55 (85) 99999-0000", "data_nascimento": "1999-04-12",
        "cidade": "Fortaleza", "estado": "CE", "pais": "Brasil", "documento": "",
    }).json()

    assert perfil["nome"] == "Ana Maria Souza"
    assert (perfil["telefone"], perfil["data_nascimento"], perfil["cidade"]) == ("+55 (85) 99999-0000", "1999-04-12", "Fortaleza")
    assert perfil["documento"] is None
    assert cliente.get("/auth/eu").json()["estado"] == "CE"
    assert cliente.patch("/auth/eu", json={"nome": ""}).status_code == 422
    assert cliente.patch("/auth/eu", json={"data_nascimento": "2999-01-01"}).status_code == 422
    assert cliente.patch("/auth/eu", json={"telefone": "abc"}).status_code == 422


def test_foto_de_perfil(sistema):
    cliente = sistema().cliente()

    assert cliente.get("/auth/eu/foto").status_code == 404
    assert cliente.put("/auth/eu/foto", json={"imagem": PNG}).status_code == 204
    foto = cliente.get("/auth/eu/foto")
    assert foto.status_code == 200 and foto.headers["content-type"] == "image/png"
    assert cliente.get("/auth/eu").json()["tem_foto"] is True

    falso = "data:image/png;base64," + base64.b64encode(b"<script>alert(1)</script>").decode()
    assert cliente.put("/auth/eu/foto", json={"imagem": falso}).status_code == 422
    assert cliente.put("/auth/eu/foto", json={"imagem": "data:text/html;base64,PGI+"}).status_code == 422
    assert cliente.delete("/auth/eu/foto").status_code == 204
    assert cliente.get("/auth/eu").json()["tem_foto"] is False


def test_trocar_senha(sistema):
    cliente = sistema().cliente()

    assert cliente.post("/auth/senha", json={"senha_atual": "errada123", "nova_senha": "NovaSenha123"}).status_code == 400
    assert cliente.post("/auth/senha", json={"senha_atual": SENHA, "nova_senha": "NovaSenha123"}).status_code == 204
    assert cliente.get("/auth/eu").status_code == 200


def test_encerrar_conta_remove_dados_pessoais(sistema):
    s = sistema()
    cliente = s.cliente()
    cliente.patch("/auth/eu", json={"telefone": "85999990000"})

    assert cliente.post("/auth/encerrar-conta", json={"senha": "errada123"}).status_code == 400
    assert cliente.post("/auth/encerrar-conta", json={"senha": SENHA}).status_code == 204
    assert cliente.get("/auth/eu").status_code == 401
    assert s.client.post("/auth/entrar", json={"email": EMAIL, "senha": SENHA}).status_code == 401
    with sessao() as banco:
        usuario = banco.scalar(select(Usuario))
        assert usuario.email.endswith("@contas.elvoo.invalid") and usuario.telefone is None
    assert s.client.post("/auth/cadastro", json={"nome": "Ana Souza", "email": EMAIL, "senha": SENHA, "aceite_termos": True}).status_code == 201
    assert s.admin().post("/auth/encerrar-conta", json={"senha": SENHA}).status_code == 409


def test_admin_desativa_e_reativa_cliente(sistema):
    s = sistema()
    cliente = s.cliente()
    admin = s.admin()
    alvo = cliente.get("/auth/eu").json()["id"]

    assert cliente.get("/usuarios").status_code == 403
    assert {u["email"] for u in admin.get("/usuarios").json()} == {EMAIL, "admin@elvoo.com"}
    assert admin.post(f"/usuarios/{alvo}/desativar").json()["ativo"] is False
    assert cliente.get("/auth/eu").status_code == 401
    assert s.client.post("/auth/entrar", json={"email": EMAIL, "senha": SENHA}).status_code == 403
    assert admin.post(f"/usuarios/{alvo}/reativar").json()["ativo"] is True
    assert s.client.post("/auth/entrar", json={"email": EMAIL, "senha": SENHA}).status_code == 200
    assert admin.post(f"/usuarios/{admin.get('/auth/eu').json()['id']}/desativar").status_code == 409


def test_companhia_cancela_voo_com_estorno_e_aviso(sistema):
    s = sistema(*TODOS)
    admin = s.admin()
    voo_id = admin.post("/voos", json=dados_voo()).json()["id"]
    ana = s.cliente("ana@exemplo.com")
    bruno = s.cliente("bruno@exemplo.com", "Bruno Lima")
    paga = ana.post("/reservas", json=dados_reserva(voo_id, "1A")).json()
    ana.post(f"/pagamentos/{paga['id']}", json=dados_cartao())
    pendente = bruno.post("/reservas", json=dados_reserva(voo_id, "1B", documento="67890")).json()

    resposta = admin.post(f"/voos/{voo_id}/cancelar", json={"motivo": "Manutenção da aeronave"})

    assert resposta.json()["status"] == "CANCELADO"
    assert ana.get(f"/reservas/{paga['id']}").json()["status"] == "CANCELADA"
    assert bruno.get(f"/reservas/{pendente['id']}").json()["status"] == "CANCELADA"
    assert ana.get(f"/pagamentos/{paga['id']}").json()["status"] == "ESTORNADO"
    assert ana.get("/notificacoes").json()["itens"][0]["titulo"] == f"Reserva {paga['localizador']} cancelada"
    assert s.client.get("/voos").json() == []
    assert admin.post(f"/voos/{voo_id}/cancelar").status_code == 409
    assert s.cliente("carla@exemplo.com").post(f"/voos/{voo_id}/cancelar").status_code == 403
    nova = bruno.post("/reservas", json=dados_reserva(voo_id, "1A", documento="67890")).json()
    assert nova["status"] == "CANCELADA"


def test_cartao_real_e_recusado_sem_ser_processado(sistema):
    s = sistema("voos", "reservas", "pagamentos")
    voo_id = s.admin().post("/voos", json=dados_voo()).json()["id"]
    cliente = s.cliente()
    reserva = cliente.post("/reservas", json=dados_reserva(voo_id)).json()

    resposta = cliente.post(f"/pagamentos/{reserva['id']}", json=dados_cartao("4111 1111 1111 1111"))

    assert resposta.status_code == 422
    assert "cartões de teste" in resposta.json()["detail"][0]["msg"]
    assert cliente.get(f"/pagamentos/{reserva['id']}").json()["tentativas"] == []
    assert cliente.post(f"/pagamentos/{reserva['id']}", json=dados_cartao("5555 5555 5555 4444")).status_code == 200


def test_admin_define_senha_temporaria_e_cliente_precisa_trocar(sistema):
    s = sistema()
    cliente = s.cliente()
    admin = s.admin()
    alvo = cliente.get("/auth/eu").json()["id"]

    resposta = admin.post(f"/usuarios/{alvo}/senha-temporaria")

    assert resposta.status_code == 200
    temporaria = resposta.json()["senha_temporaria"]
    assert len(temporaria) == 11 and any(c.isdigit() for c in temporaria) and any(c.isalpha() for c in temporaria)
    assert cliente.get("/auth/eu").status_code == 401
    assert s.client.post("/auth/entrar", json={"email": EMAIL, "senha": SENHA}).status_code == 401
    assert s.client.post("/auth/entrar", json={"email": EMAIL, "senha": temporaria}).status_code == 200
    assert s.client.get("/auth/eu").json()["trocar_senha"] is True
    assert {u["email"]: u["trocar_senha"] for u in admin.get("/usuarios").json()}[EMAIL] is True

    igual = s.client.post("/auth/senha", json={"senha_atual": temporaria, "nova_senha": temporaria})
    assert igual.status_code == 400
    assert s.client.post("/auth/senha", json={"senha_atual": temporaria, "nova_senha": "MinhaNova123"}).status_code == 204
    assert s.client.get("/auth/eu").json()["trocar_senha"] is False


def test_senha_temporaria_tem_restricoes(sistema):
    s = sistema()
    cliente = s.cliente()
    admin = s.admin()
    outro_admin = s.admin("outro-admin@elvoo.com")
    alvo = cliente.get("/auth/eu").json()["id"]

    assert cliente.post(f"/usuarios/{alvo}/senha-temporaria").status_code == 403
    assert s.client.post(f"/usuarios/{alvo}/senha-temporaria").status_code == 401
    assert admin.post(f"/usuarios/{admin.get('/auth/eu').json()['id']}/senha-temporaria").status_code == 409
    assert admin.post(f"/usuarios/{outro_admin.get('/auth/eu').json()['id']}/senha-temporaria").status_code == 409
    assert admin.post("/usuarios/999/senha-temporaria").status_code == 409
    primeira = admin.post(f"/usuarios/{alvo}/senha-temporaria").json()["senha_temporaria"]
    segunda = admin.post(f"/usuarios/{alvo}/senha-temporaria").json()["senha_temporaria"]
    assert primeira != segunda
    assert s.client.post("/auth/entrar", json={"email": EMAIL, "senha": primeira}).status_code == 401
