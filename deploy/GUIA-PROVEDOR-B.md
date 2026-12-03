# Guia do Provedor B (Trabalho 3.1)

Este guia sobe **Passageiros, Pagamentos, Notificações e Saga** na VM do Provedor B.
Contas, Voos, Reservas e o gateway nginx ficam na EC2 do Provedor A.

Todos os IPs, chaves e caminhos daqui são **exemplos**. Os valores reais ficam só
nas máquinas, nunca no Git.

| Provedor | Máquina | IP fixo de exemplo | Serviços (porta) |
|---|---|---|---|
| A (AWS) | EC2 com Elastic IP | `203.0.113.10` | gateway nginx (80), Contas (8001), Voos (8002), Reservas (8003) |
| B | VM com IP estático | `198.51.100.20` | Passageiros (8004), Pagamentos (8005), Notificações (8006), Saga (8007) |

Cada serviço é um processo uvicorn com o próprio banco SQLite. Eles conversam por
HTTP nas rotas `/interno`, protegidas pelo cabeçalho `X-Chave-Interna`.

## 1. IP fixo e firewall

1. **IP fixo nos dois lados.** O Provedor A usa Elastic IP na EC2, e o B, um IP
   estático na VM. O firewall e o `RESERVAS_PARES` apontam para esses IPs, então
   reiniciar uma máquina não quebra nada.
2. **Firewall do B:** as portas 8004 a 8007 aceitam conexões **só do IP do A**. O
   SSH (22) aceita só o IP de quem administra a VM. O resto fica fechado.
3. **Firewall do A**, configurado pelo Francisco: as portas 8001 a 8003 aceitam
   conexões **só do IP do B**, e a 80 fica pública.

   O B também chama o A. Pagamentos e Notificações validam a sessão em Contas, e
   Pagamentos e Saga mandam eventos para Voos e Reservas.

Exemplo com `ufw` na VM do B:

```bash
sudo ufw default deny incoming
sudo ufw allow from SEU_IP_DE_ADMINISTRACAO to any port 22 proto tcp
sudo ufw allow from 203.0.113.10 to any port 8004:8007 proto tcp
sudo ufw enable
```

Se o provedor B tiver um firewall próprio no painel, configure lá as mesmas regras.
Com o túnel WireGuard da seção 9, essas regras mudam.

## 2. Instalação

```bash
sudo apt update && sudo apt install -y python3 python3-venv git
sudo useradd --system --home /opt/elvoo --shell /usr/sbin/nologin elvoo
sudo mkdir -p /opt/elvoo /var/lib/elvoo /etc/elvoo
sudo git clone https://github.com/EriveltonJr/reservas-aereas.git /opt/elvoo/reservas-aereas
cd /opt/elvoo/reservas-aereas
sudo python3 -m venv .venv
sudo .venv/bin/pip install -r requirements.txt
sudo chown -R elvoo:elvoo /var/lib/elvoo
sudo chmod 700 /var/lib/elvoo
```

O código fica com dono root e só leitura para o usuário `elvoo`. O serviço só
escreve em `/var/lib/elvoo`.

## 3. Configuração (fora do repositório)

```bash
sudo cp .env.exemplo /etc/elvoo/elvoo.env
sudo nano /etc/elvoo/elvoo.env
sudo chown root:root /etc/elvoo/elvoo.env
sudo chmod 600 /etc/elvoo/elvoo.env
```

O systemd lê o `EnvironmentFile` como root, antes de trocar para o usuário
`elvoo`. Por isso o arquivo pode ter dono root e permissão 600.

Na instalação com systemd, o arquivo precisa de duas variáveis:

- `RESERVAS_CHAVE_INTERNA`: precisa ser **a mesma** em todos os serviços dos dois
  provedores. Gere com `python -c "import secrets; print(secrets.token_urlsafe(32))"`,
  combine a chave com o Francisco por um canal privado e nunca a coloque em
  commit, issue ou print.
- `RESERVAS_PARES`: no Provedor B, acrescente esta linha, usando os IPs fixos
  reais. A linha `PROVEDOR_B_IP` do exemplo só é usada na execução com contêineres
  do Provedor A e pode ser apagada aqui.

```text
RESERVAS_PARES=contas=http://203.0.113.10:8001,voos=http://203.0.113.10:8002,reservas=http://203.0.113.10:8003,passageiros=http://127.0.0.1:8004,pagamentos=http://127.0.0.1:8005,notificacoes=http://127.0.0.1:8006,saga=http://127.0.0.1:8007
```

As variáveis que mudam de um serviço para outro (`RESERVAS_MODULOS`,
`RESERVAS_DATABASE_URL` e `SERVIR_SITE`) ficam na unidade systemd de cada
serviço. **Não as coloque no `elvoo.env`**: o systemd dá prioridade ao
`EnvironmentFile`, e todos os serviços ficariam com o mesmo módulo.

## 4. Serviços systemd

```bash
for s in passageiros pagamentos notificacoes saga; do
  sudo cp deploy/servicos/elvoo-$s.service.exemplo /etc/systemd/system/elvoo-$s.service
done
sudo systemctl daemon-reload
```

As unidades:
- rodam com o usuário `elvoo`, sem privilégios e sem shell;
- usam `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome` e `PrivateTmp`;
- só escrevem em `/var/lib/elvoo`;
- usam `UMask=0077`, para que os bancos já nasçam com permissão 600.

Se algum banco existir de antes, ajuste a permissão:

```bash
sudo chmod 600 /var/lib/elvoo/*.db
```

Use **um worker por serviço**, porque a deduplicação de eventos e o disjuntor
ficam na memória do processo.

## 5. Ordem de subida e checagem rápida

Siga esta ordem, nos dois provedores:

1. **Passageiros** (B) e **Contas** (A)
2. **Voos** e **Reservas** (A)
3. **Pagamentos**, **Notificações** e **Saga** (B)

```bash
sudo systemctl enable --now elvoo-passageiros
sudo systemctl enable --now elvoo-pagamentos elvoo-notificacoes elvoo-saga
```

Checagem rápida antes do teste conjunto. Faça um POST em `/interno/eventos` **sem**
a chave e veja a resposta:

```bash
for porta in 8004 8005 8006 8007; do
  printf "%s: " $porta
  curl -s -o /dev/null -w "%{http_code}\n" -m 3 -X POST http://127.0.0.1:$porta/interno/eventos
done
```

| Resposta | Significado |
|---|---|
| `401` | Serviço no ar e com a chave configurada (esperado) |
| `503` | Serviço no ar, mas sem `RESERVAS_CHAVE_INTERNA`: confira o `.env` |
| `000` | Serviço fora do ar: veja `journalctl -u elvoo-<serviço> -n 50` |

Repita o mesmo laço **a partir da EC2**, trocando `127.0.0.1` pelo IP do B. As
portas 8004 a 8007 devem responder 401. De qualquer outra máquina, a conexão deve
expirar, porque o firewall bloqueia.

## 6. Criar o administrador (Provedor A)

O admin fica no banco do Contas, então o comando precisa apontar para ele:

```bash
cd /opt/elvoo/reservas-aereas
sudo -u elvoo env RESERVAS_DATABASE_URL=sqlite:////var/lib/elvoo/contas.db \
  .venv/bin/python -m app.modulos.contas criar-admin admin@exemplo.com --nome "Administrador"
sudo chmod 600 /var/lib/elvoo/contas.db
```

O comando pede a senha no terminal, e ela não fica salva em nenhum arquivo.

## 7. Teste conjunto

Pelo endereço público do gateway (`http://203.0.113.10/` no exemplo):

1. Crie uma conta, preencha o perfil em **Minha conta** e envie uma foto.
2. Faça uma reserva e pague com o cartão de teste `4242 4242 4242 4242`. A
   reserva fica confirmada.
3. Abra as notificações: deve aparecer "Reserva … confirmada".

## 8. Teste de falha (Pagamentos desligado)

```bash
sudo systemctl stop elvoo-pagamentos
```

- O site **continua de pé**: dá para navegar, ver voos e entrar na conta.
- Enquanto o Pagamentos estiver fora, as rotas `/pagamentos` respondem **503**,
  com a mensagem "Serviço temporariamente indisponível".
- Cada chamada entre serviços tem **3 tentativas**, com espera exponencial e
  jitter (base de 0,5 s, teto de 2 s), limite de conexão de 1 s e de leitura de 3 s.
  Uma queda curta, dentro desse intervalo, se recupera nas próprias tentativas.
- Quando um destino falha nas 3 tentativas, o **disjuntor** passa a pular esse
  destino por cerca de 30 s. Só a primeira ação depois da queda fica mais lenta.
  Na medição local, a primeira reserva com o Pagamentos fora levou cerca de 5 s,
  e as seguintes menos de 0,5 s.
- **Não há fila persistente.** Os eventos enviados durante a queda se perdem e
  aparecem no log. Uma reserva criada com o Pagamentos fora fica sem cobrança e
  **não é retomada sozinha**: cancele e faça outra depois que o serviço voltar.

```bash
sudo systemctl start elvoo-pagamentos
```

Os logs (`journalctl -u elvoo-<serviço>`) registram só o tipo do evento, o serviço
de destino e o status. Nunca registram cookie, chave, senha, documento, telefone,
e-mail, foto ou cartão.

## 9. Túnel WireGuard (recomendado)

**Sem o túnel, o tráfego entre os provedores é HTTP puro pela internet.** O
WireGuard criptografa esse tráfego e tira as portas 8001 a 8007 da internet.

IPs privados do túnel (exemplo): A = `10.10.0.1`, B = `10.10.0.2`.

Em **cada** VM, gere o par de chaves na própria máquina. A chave privada nunca sai
da VM nem entra no repositório; só a chave pública é trocada.

```bash
sudo apt install -y wireguard
sudo sh -c 'umask 077; wg genkey > /etc/wireguard/privada; wg pubkey < /etc/wireguard/privada > /etc/wireguard/publica'
sudo cat /etc/wireguard/publica
```

`/etc/wireguard/wg0.conf` no **A** (permissão 600):

```ini
[Interface]
Address = 10.10.0.1/24
ListenPort = 51820
PrivateKey = CHAVE_PRIVADA_DO_A

[Peer]
PublicKey = CHAVE_PUBLICA_DO_B
Endpoint = 198.51.100.20:51820
AllowedIPs = 10.10.0.2/32
PersistentKeepalive = 25
```

`/etc/wireguard/wg0.conf` no **B** (permissão 600):

```ini
[Interface]
Address = 10.10.0.2/24
ListenPort = 51820
PrivateKey = CHAVE_PRIVADA_DO_B

[Peer]
PublicKey = CHAVE_PUBLICA_DO_A
Endpoint = 203.0.113.10:51820
AllowedIPs = 10.10.0.1/32
PersistentKeepalive = 25
```

```bash
sudo systemctl enable --now wg-quick@wg0
ping -c 3 10.10.0.1
```

O último comando é no B; no A, use `10.10.0.2`.

Com o túnel no ar:

- **Firewall dos dois lados:** abrir só **UDP 51820** entre os dois IPs fixos. As
  portas dos serviços passam a aceitar só pela interface do túnel (no B:
  `sudo ufw allow in on wg0 from 10.10.0.1 to any port 8004:8007 proto tcp`; no A,
  o equivalente para 8001 a 8003 a partir de `10.10.0.2`). As regras públicas
  dessas portas saem.
- **`RESERVAS_PARES` passa a usar os IPs do túnel:** `10.10.0.1` para Contas, Voos
  e Reservas, e `10.10.0.2` para Passageiros, Pagamentos, Notificações e Saga.
- **Cada serviço passa a escutar só no IP do túnel**, em vez de `0.0.0.0`:
  `10.10.0.1` no A e `10.10.0.2` no B. Assim, a porta fica fechada para a
  internet mesmo se uma regra de firewall for apagada sem querer. Sem o túnel,
  `0.0.0.0` com o firewall restrito por IP é aceitável.

  A mudança é no `--host` da linha `ExecStart` de cada unidade, em
  `/etc/systemd/system/elvoo-<serviço>.service`. No B, por exemplo:

  ```ini
  ExecStart=/opt/elvoo/reservas-aereas/.venv/bin/python -m uvicorn app.main:criar_app --factory --host 10.10.0.2 --port 8005 --workers 1 --no-server-header
  ```

  Para trocar de uma vez em todas as unidades do B (no A, use `10.10.0.1`):

  ```bash
  sudo sed -i 's/--host 0.0.0.0/--host 10.10.0.2/' /etc/systemd/system/elvoo-*.service
  sudo systemctl daemon-reload
  sudo systemctl restart elvoo-passageiros elvoo-pagamentos elvoo-notificacoes elvoo-saga
  ```

  Nas unidades, acrescente `wg-quick@wg0.service` à linha `After=`. Assim, o
  serviço só sobe depois que o túnel e o IP dele existem.

- **Nada mais aponta para `127.0.0.1`**, porque o serviço não escuta mais nesse
  endereço:
  - no `RESERVAS_PARES`, os módulos da própria VM também usam o IP do túnel;
  - no nginx do A, todos os upstreams mudam: Contas, Voos e Reservas para
    `10.10.0.1`, e Pagamentos e Notificações para `10.10.0.2`;
  - na checagem por `curl` da seção 5, use o IP do túnel no lugar de `127.0.0.1`.

## 10. Modelo de dados e segurança

| Serviço | Provedor | O que guarda |
|---|---|---|
| Contas | A | nome, e-mail, hash da senha, papel e sessões (só o hash do token) |
| Voos | A | voos, assentos e preços |
| Reservas | A | localizador, voo, assento, `passageiro_id`, `conta_id`, status e valor |
| Passageiros | B | dados do passageiro (nome, documento, e-mail) e perfil da conta (telefone, data de nascimento, documento, cidade, estado, país e foto) |
| Pagamentos | B | cobranças: valor, status, bandeira e os 4 últimos dígitos de cartões de teste |
| Notificações | B | avisos de cada conta (título, mensagem e reserva) |
| Saga | B | nenhum dado; só coordena as compensações |

**Passa em trânsito pelo A, sem ser gravado:**
- os dados do passageiro no `POST /reservas`, que Reservas repassa ao Passageiros;
- o perfil e a foto nas rotas `/auth/eu` e `/auth/eu/foto`, que Contas repassa ao
  Passageiros;
- o cartão de teste no `POST /pagamentos`, que o gateway repassa ao Pagamentos.

**Dados pessoais.** Cada serviço guarda só o que usa, pelo princípio da necessidade
da LGPD (art. 6º, III: "limitação do tratamento ao mínimo necessário para a
realização de suas finalidades"). O site tem as mesmas funcionalidades do
monólito; os dados sensíveis só mudaram de lugar. Os eventos entre serviços levam
apenas identificadores, valores, assento, localizador e motivo.

**Se o Passageiros estiver fora:** a edição do perfil, a foto e o encerramento de
conta respondem 503, e nada é apagado pela metade. O site continua funcionando:
`/auth/eu` responde com os dados do Contas (nome, e-mail e papel) e os campos
pessoais vazios, e a lista de clientes do admin vem sem cidade, estado e telefone.
Login, cadastro, sessão e busca de voos não dependem do Passageiros. Quando ele
volta, os dados aparecem de novo.

**Limitações conhecidas:**
- Sem o túnel WireGuard, o tráfego entre os provedores é HTTP puro. Por ele passam
  o cookie de sessão, a chave interna, os dados do passageiro, o perfil, a foto e
  o cartão de teste.
- A **mesma chave interna** vale para todos os serviços. Se ela vazar, é preciso
  trocar em todos e reiniciá-los.
- A deduplicação de eventos fica **em memória**. Se um serviço reiniciar entre duas
  entregas do mesmo evento, a segunda é processada de novo. Por exemplo, uma
  notificação pode aparecer repetida.
- **Um worker por serviço**, pelo mesmo motivo.
- **Sem fila persistente:** eventos enviados para um serviço fora do ar se perdem
  depois das tentativas.

**Referências:**
- BRASIL. Lei nº 13.709, de 14 de agosto de 2018 (LGPD), art. 6º, III.
  <https://planalto.gov.br/ccivil_03/_ato2015-2018/2018/lei/L13709compilado.htm>
- GARCIA-MOLINA, H.; SALEM, K. Sagas. Princeton University, TR-070-87, 1987
  (ACM SIGMOD 1987). <https://www.cs.princeton.edu/research/techreps/598>
- RICHARDSON, C. Pattern: Database per service. microservices.io.
  <https://microservices.io/patterns/data/database-per-service>
- AWS. Well-Architected Framework, REL05-BP03 Control and limit retry calls.
  <https://docs.aws.amazon.com/wellarchitected/latest/framework/rel05-bp03.md>
- CHANDRAMOULI, R. Security Strategies for Microservices-based Application
  Systems. NIST SP 800-204, 2019. <https://doi.org/10.6028/NIST.SP.800-204>
- PCI SECURITY STANDARDS COUNCIL. How do I reduce the scope of a PCI DSS
  assessment? <https://www.pcisecuritystandards.org/faq/articles/Frequently_Asked_Question/How-do-I-reduce-the-scope-of-a-PCI-DSS-assessment>.
  A segmentação de rede é **recomendada, e não exigida**, pelo PCI DSS para
  reduzir o escopo da avaliação. Aqui ela inspira a separação entre os provedores,
  e só cartões de teste são aceitos.

## 11. Ao fim da entrega (evitar custo)

1. Interrompa as duas VMs. **Interromper (stop), nunca encerrar (terminate)**:
   encerrar apaga o disco e os bancos.
2. Libere os dois IPs fixos: o Elastic IP na AWS e o IP estático no provedor B.
   Um IP reservado e parado continua sendo cobrado.
3. Para retomar, reserve IPs novos e atualize o firewall dos dois lados, o
   `RESERVAS_PARES` dos dois `.env`, o nginx e os `Endpoint` do WireGuard.
