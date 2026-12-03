# ELVoo · Reservas Aéreas

Sistema de reservas de passagens aéreas desenvolvido em quatro etapas na
disciplina: começou como um **monólito modular orientado a eventos**, ganhou uma
imagem de contêiner, foi dividido em **sete serviços em dois provedores de nuvem**
(AWS e Azure) e, por fim, voltou a ser empacotado em contêineres com **Docker
Compose**. O mesmo código roda nos quatro formatos; o que muda é a forma de
implantar e de comunicar os módulos.

O site **ELVoo** (**E**rivelton + **L**iedson + Voo) tem busca de voos, mapa de
assentos, checkout com cartão simulado, área do cliente, notificações e painel de
administração, com regras inspiradas em companhias aéreas reais.

> Projeto acadêmico de **Francisco Erivelton** e **Liedson**. É um ambiente
> controlado: use apenas dados fictícios. Só cartões de teste são aceitos, e nenhum
> valor é cobrado.

## Sumário

- [Equipe](#equipe)
- [Evolução do projeto](#evolução-do-projeto)
- [Etapa 2.1 · Monólito modular orientado a eventos](#etapa-21--monólito-modular-orientado-a-eventos)
- [Etapa 2.2 · Monólito em contêiner na AWS](#etapa-22--monólito-em-contêiner-na-aws)
- [Etapa 3.1 · Sistema distribuído em AWS e Azure](#etapa-31--sistema-distribuído-em-aws-e-azure)
- [Etapa 3.2 · Sistema distribuído com contêineres](#etapa-32--sistema-distribuído-com-contêineres)
- [Comparação das arquiteturas](#comparação-das-arquiteturas)
- [Arquitetura final](#arquitetura-final)
- [Modelo de dados e segurança](#modelo-de-dados-e-segurança)
- [Funcionalidades do site](#funcionalidades-do-site)
- [API](#api)
- [Como clonar e testar](#como-clonar-e-testar)
- [Testes automatizados](#testes-automatizados)
- [Estrutura do repositório](#estrutura-do-repositório)
- [Referências](#referências)

## Equipe

| Integrante | Responsável por |
|---|---|
| **Francisco Erivelton** | Infraestrutura do monólito (banco, barramento de eventos, contratos e carregamento dos módulos); módulos **Contas**, **Voos** e **Reservas**; checkout; interface web **ELVoo**; testes e documentação; arquitetura distribuída (3.1); conteinerização do Provedor A (3.2) e implantação na **AWS** |
| **Liedson** | Módulos **Passageiros**, **Pagamentos**, **Notificações** e **Saga**; primeira conteinerização (2.2); Provedor B na **Azure** |

## Evolução do projeto

| Etapa | Arquitetura | Implantação | Marco no repositório |
|---|---|---|---|
| **2.1** | Monólito modular orientado a eventos | Um processo Python numa instância Amazon EC2 | tag `base-v1` e PR #1 |
| **2.2** | O mesmo monólito, empacotado em imagem | Imagem testada localmente, publicada no Amazon ECR e executada no Amazon ECS (Fargate) | commit `5660fad` |
| **3.1** | Sete serviços distribuídos em dois provedores | Processos com systemd e gateway nginx: AWS (EC2) e Azure (VM) | tags `distribuido-v1` e `distribuido-v1.1` |
| **3.2** | Os mesmos sete serviços, em contêineres | Docker Compose no Provedor A (AWS) | tag `containers-v1` |

## Etapa 2.1 · Monólito modular orientado a eventos

Uma única aplicação FastAPI, com módulos isolados. Cada módulo tem as próprias
tabelas, e eles só se comunicam por um **barramento de eventos em memória**. O
fluxo da reserva é coordenado por uma **saga**, que desfaz os passos anteriores
quando o assento está indisponível, o prazo de pagamento expira ou o cliente
cancela. A aplicação foi implantada na AWS, numa instância **EC2** t3.micro na
região us-east-2 (Ohio).

```mermaid
flowchart LR
    Cliente([Navegador · ELVoo]) --> API[FastAPI]
    API --> Contas & Voos & Reservas & Pagamentos & Notificacoes
    Reservas -- criar_ou_validar --> Passageiros
    Voos & Reservas & Pagamentos & Notificacoes[Notificações] & Saga <--> Bus{{Barramento de eventos}}
```

| Módulo | Papel |
|---|---|
| `contas` | Cadastro, login, sessão e papéis de cliente e administrador |
| `voos` | Voos com horários, assentos e preço; bloqueio e liberação de assentos |
| `reservas` | Reserva com localizador, estados `PENDENTE`, `CONFIRMADA` e `CANCELADA` e política de cancelamento |
| `passageiros` | Cadastro do passageiro; único módulo com os dados pessoais dele |
| `pagamentos` | Cobrança com prazo, checkout com cartão simulado, expiração e estorno |
| `notificacoes` | Avisos na conta do cliente e avisos operacionais para o administrador |
| `saga` | Coordena as compensações: libera o assento e cancela a reserva |

**Decisões de projeto:**

- **Sem venda dupla:** o assento é bloqueado com um único `UPDATE ... WHERE status = 'LIVRE'`. Se nenhuma linha muda, outra reserva chegou antes.
- **Publicação depois do commit:** nenhum evento anuncia algo que ainda pode ser desfeito por rollback.
- **Isolamento:** tabelas prefixadas pelo módulo e nenhuma chave estrangeira entre módulos. Foi isso que permitiu separar os bancos nas etapas seguintes sem mudar o modelo de dados.
- **Dados pessoais:** Reservas guarda só o `passageiro_id`; nome, documento e e-mail ficam em Passageiros (minimização da LGPD).
- **Compensações idempotentes:** liberar um assento já livre ou cancelar uma reserva já cancelada não gera erro.
- **Pagamento seguro:** do cartão só ficam a bandeira e os 4 últimos dígitos; o número completo e o CVV nunca são gravados.

**Fluxo da reserva:**

```mermaid
sequenceDiagram
    participant C as Cliente
    participant R as Reservas
    participant V as Voos
    participant P as Pagamentos
    participant N as Notificações
    C->>R: POST /reservas
    R->>V: ReservaCriada
    V->>P: AssentoBloqueado (abre cobrança de 15 min)
    R-->>C: 201 PENDENTE + localizador
    C->>P: POST /pagamentos/{reserva}
    P->>R: PagamentoAprovado
    R->>N: ReservaConfirmada
```

| Falha | Compensação da Saga | Resultado |
|---|---|---|
| `AssentoIndisponivel` | `CancelarReserva` | Reserva cancelada |
| `PrazoPagamentoExpirado` | `LiberarAssento` + `CancelarReserva` | Assento livre e reserva cancelada |
| `CancelamentoSolicitado` | `LiberarAssento` + `CancelarReserva` | Assento livre, reserva cancelada e estorno se já paga |

| Evento | Publicado por | Consumido por |
|---|---|---|
| `ReservaCriada` | Reservas | Voos, Pagamentos, Notificações |
| `AssentoBloqueado` / `AssentoIndisponivel` | Voos | Pagamentos / Saga |
| `PagamentoAprovado` / `PagamentoRecusado` | Pagamentos | Reservas / Notificações |
| `PrazoPagamentoExpirado` / `PagamentoEstornado` | Pagamentos | Saga / Notificações |
| `ReservaConfirmada` / `ReservaCancelada` | Reservas | Notificações, Pagamentos |
| `CancelamentoSolicitado` | Reservas | Saga |
| `VooCancelado` | Voos | Reservas |
| `LiberarAssento` / `CancelarReserva` | Saga | Voos / Reservas |

Campos e regras completas: [`docs/CONTRATOS.md`](docs/CONTRATOS.md).

## Etapa 2.2 · Monólito em contêiner na AWS

O monólito foi empacotado numa imagem Docker, sem mudar o código. O
[`docker-compose.yml`](docker-compose.yml) sobe esse único contêiner na porta 8000,
com o banco SQLite num volume. A configuração foi feita e testada localmente; depois,
a imagem foi publicada no **Amazon ECR** e executada no **Amazon ECS com Fargate**
(0,25 vCPU e 0,5 GB).

```mermaid
flowchart LR
    Cliente([Navegador · ELVoo]) -- "HTTP :8000" --> Tarefa
    subgraph AWS[AWS]
        ECR[(Amazon ECR · imagem)] -.-> Tarefa
        subgraph Tarefa[Tarefa ECS Fargate]
            App[Monólito FastAPI + SQLite]
        end
    end
```

**O que essa etapa trouxe:** implantação reproduzível e o mesmo ambiente em
qualquer máquina. **O que ainda faltava:** o banco ficava dentro da tarefa e era
apagado a cada nova tarefa, e tudo continuava sendo um processo só: se ele caísse,
o sistema inteiro caía.

## Etapa 3.1 · Sistema distribuído em AWS e Azure

Os mesmos módulos passaram a rodar como **sete processos independentes, em dois
provedores de nuvem**, cada um com o **próprio banco**, conversando por HTTP. O
código continua único: a variável `RESERVAS_MODULOS` escolhe o que cada processo
carrega. Sem as variáveis de distribuição, tudo roda como monólito.

```mermaid
flowchart LR
    Cliente([Navegador · ELVoo]) -- "HTTP :80" --> Gateway

    subgraph A[Provedor A · AWS]
        Gateway[Gateway nginx]
        Contas[Contas + site :8001]
        Voos[Voos :8002]
        Reservas[Reservas :8003]
    end

    subgraph B[Provedor B · Azure]
        Passageiros[Passageiros :8004]
        Pagamentos[Pagamentos :8005]
        Notificacoes[Notificações :8006]
        Saga[Saga :8007]
    end

    Gateway -- "/, /auth, /usuarios" --> Contas
    Gateway -- "/voos" --> Voos
    Gateway -- "/reservas" --> Reservas
    Gateway -- "/pagamentos" --> Pagamentos
    Gateway -- "/notificacoes" --> Notificacoes

    Reservas -- "/interno/passageiros" --> Passageiros
    Contas -- "/interno/perfis e /interno/fotos" --> Passageiros
    Voos & Reservas & Pagamentos & Notificacoes -- "/interno/autenticacao/validar" --> Contas

    Voos & Reservas & Pagamentos & Notificacoes & Saga <-.-> Eventos{{"Eventos · POST /interno/eventos"}}
```

- **Gateway:** único ponto aberto ao navegador. Bloqueia `/interno` e a documentação
  da API e responde 503 amigável quando Pagamentos ou Notificações estão fora do ar.
- **Chamadas síncronas** (linhas cheias): rotas `/interno` protegidas pelo
  cabeçalho `X-Chave-Interna`, comparado em tempo constante.
- **Eventos** (linhas pontilhadas): o barramento em memória do monólito vira um
  `POST /interno/eventos` enviado direto a cada serviço consumidor. Quem origina o
  evento coordena a fila, e os eventos gerados pelo receptor voltam na resposta, o
  que mantém a mesma ordem do monólito. Não existe um servidor de mensagens separado.
- **Resiliência:** cada envelope leva um `event_id` e o receptor descarta repetições;
  as chamadas têm 3 tentativas com espera exponencial e jitter, limite de conexão de
  1 s e um disjuntor de 30 s por destino. A queda de um serviço afeta só o que
  depende dele, e o painel do site mostra o aviso apenas no bloco afetado.
- **Banco:** um SQLite por serviço; não há banco compartilhado.
- **Implantação:** processos uvicorn com systemd (usuário sem privilégios e
  `ProtectSystem=strict`), IP fixo nos dois lados e firewall restrito ao IP do outro
  provedor. Recomenda-se um túnel WireGuard entre as VMs (`10.10.0.1` ↔ `10.10.0.2`).

Exemplos de configuração em [`deploy/`](deploy/) e passo a passo de subida,
checagem, teste de falha e WireGuard em
[`deploy/GUIA-PROVEDOR-B.md`](deploy/GUIA-PROVEDOR-B.md).

## Etapa 3.2 · Sistema distribuído com contêineres

A arquitetura da 3.1 foi mantida, mas cada serviço passou a rodar num contêiner.
Uma **única imagem** serve a todos os serviços, e a variável `RESERVAS_MODULOS`
decide o que cada contêiner carrega.

- [`Dockerfile`](Dockerfile): dois estágios, `python:3.12-slim`, usuário sem
  privilégios (UID 1001). A imagem leva só `app/` e as dependências: nada de `.env`,
  bancos, `.git` ou testes.
- [`compose.aws.yml`](compose.aws.yml): o lado AWS, com healthchecks,
  `restart: unless-stopped`, inicialização na ordem por saúde, sistema de arquivos
  somente leitura e sem capabilities.
- [`deploy/nginx/elvoo.conf.template`](deploy/nginx/elvoo.conf.template): o gateway,
  com as mesmas regras da 3.1.

| Serviço | Porta no host | Limite de memória | Uso medido em teste |
|---|---|---|---|
| gateway (`nginx:1.27-alpine`) | 80 | 64 MB | 10 MB |
| contas (com o site) | 8001 | 192 MB | 73 MB |
| voos | 8002 | 160 MB | 55 MB |
| reservas | 8003 | 160 MB | 58 MB |

São 576 MB de limite no total, o que cabe numa EC2 t3.micro de 1 GB. Os serviços se
encontram pelo nome na rede do compose (`http://contas:8000`), e o endereço do
Provedor B vem da variável `PROVEDOR_B_IP`. O Provedor B pode usar a mesma imagem,
mudando só `RESERVAS_MODULOS`.

O Docker publica as portas com regras próprias no iptables, por fora do `ufw`. Por
isso, as portas 8001 a 8003 devem ser restritas ao IP do Provedor B no Security
Group da AWS ou na chain `DOCKER-USER`, que também é o jeito de simular a queda do
Provedor B (veja [Como clonar e testar](#5-provedor-a-com-docker-compose-etapa-32)).

## Comparação das arquiteturas

| Aspecto | 2.1 Monólito | 2.2 Contêiner | 3.1 Distribuído | 3.2 Distribuído em contêineres |
|---|---|---|---|---|
| Processos | 1 | 1 | 7, em duas nuvens | 7, cada um num contêiner |
| Banco | 1 SQLite, tabelas por módulo | 1 SQLite, perdido a cada nova tarefa | 1 SQLite por serviço | 1 SQLite por serviço, em bind mount |
| Comunicação entre módulos | Chamadas e eventos em memória | Chamadas e eventos em memória | HTTP com chave interna | HTTP com chave interna, nomes de serviço na rede do compose |
| Ponto de entrada | FastAPI | FastAPI na porta 8000 | Gateway nginx | Gateway nginx em contêiner |
| Falha de um módulo | Derruba o sistema | Derruba o sistema | Afeta só quem depende dele | Afeta só quem depende dele, com reinício automático |
| Configuração e segredos | Variáveis locais | Definição da tarefa | `.env` fora do repositório e unidades systemd | `env_file` fora do repositório e `compose.aws.yml` |
| Como sobe | `uvicorn` na EC2 | `docker compose up` local e ECS na nuvem | `systemctl` em cada VM | `docker compose up` em cada provedor |
| Complexidade de operação | Baixa | Baixa | Alta | Média |

O que muda de verdade ao distribuir são as **falhas parciais** e a **consistência
entre bancos**: sem transação comum, a consistência vem dos eventos, da saga e das
compensações. Os contêineres não mudam a arquitetura; padronizam o ambiente,
isolam os serviços e simplificam a subida e o reinício.

## Arquitetura final

```mermaid
flowchart LR
    Cliente([Navegador · ELVoo]) -- "HTTP :80" --> Gateway

    subgraph A[Provedor A · AWS EC2 · Docker Compose]
        Gateway[gateway · nginx]
        Contas[contas + site]
        Voos[voos]
        Reservas[reservas]
        DA[(contas.db)]
        DV[(voos.db)]
        DR[(reservas.db)]
        Contas --- DA
        Voos --- DV
        Reservas --- DR
    end

    subgraph B[Provedor B · Azure]
        Passageiros[passageiros]
        Pagamentos[pagamentos]
        Notificacoes[notificações]
        Saga[saga]
        DP[(passageiros.db)]
        DG[(pagamentos.db)]
        DN[(notificacoes.db)]
        Passageiros --- DP
        Pagamentos --- DG
        Notificacoes --- DN
    end

    Gateway --> Contas & Voos & Reservas
    Gateway -- "/pagamentos, /notificacoes" --> Pagamentos & Notificacoes
    A -. "HTTP /interno · chave interna · WireGuard recomendado" .- B
```

## Modelo de dados e segurança

No modo distribuído, os dados pessoais e de pagamento ficam no Provedor B. O site
mantém as mesmas funcionalidades do monólito.

| Serviço | Provedor | O que guarda |
|---|---|---|
| Contas | A | nome, e-mail, hash da senha, papel e sessões (só o hash do token) |
| Voos | A | voos, assentos e preços |
| Reservas | A | localizador, voo, assento, `passageiro_id`, `conta_id`, status e valor |
| Passageiros | B | dados do passageiro (nome, documento, e-mail) e perfil da conta (telefone, data de nascimento, documento, cidade, estado, país e foto) |
| Pagamentos | B | cobranças: valor, status, bandeira e os 4 últimos dígitos de cartões de teste |
| Notificações | B | avisos de cada conta |
| Saga | B | nenhum dado; só coordena as compensações |

**Passa em trânsito pelo A, sem ser gravado:** os dados do passageiro no
`POST /reservas`, o perfil e a foto em `/auth/eu` e `/auth/eu/foto` e o cartão de
teste no `POST /pagamentos`.

**Segurança da aplicação:**

- Senhas com hash `scrypt` e sal aleatório; nunca são devolvidas pela API.
- Sessão em cookie `HttpOnly` e `SameSite=Strict`, com validade de 8 horas.
- Proteção contra CSRF: alterações exigem o cabeçalho `X-Requested-With`.
- Bloqueio de 15 minutos após 5 tentativas de login erradas, com mensagem que não revela se o e-mail existe.
- Cada cliente só acessa as próprias reservas, pagamentos e notificações; rotas de administração exigem o papel `ADMIN`.
- Cabeçalhos de segurança: Content-Security-Policy, X-Frame-Options, X-Content-Type-Options e Referrer-Policy.

**Segurança entre serviços:**

- Rotas `/interno` com `X-Chave-Interna` comparada em tempo constante, corpo validado e limite de tamanho; sem a chave configurada, respondem 503.
- O gateway bloqueia `/interno`, `/docs`, `/redoc` e `/openapi.json`, limita o corpo a 1 MB e oculta a versão do servidor.
- Os logs registram só o tipo do evento, o destino e o status: nunca cookie, chave, senha, documento, e-mail, foto ou cartão.
- Nenhum segredo, IP real ou banco no repositório: os exemplos usam `TROCAR_ESTA_CHAVE` e IPs de documentação (`203.0.113.10` e `198.51.100.20`).

## Funcionalidades do site

O site fica em [`app/web/`](app/web/), em HTML, CSS e JavaScript, sem bibliotecas.

- **Página inicial:** destaques, busca por origem, destino e data e lista de voos com horários e duração.
- **Conta:** cadastro com aceite dos termos, login, foto de perfil, dados pessoais opcionais, troca de senha e encerramento da conta.
- **Compra:** mapa da cabine, dados do passageiro e checkout com cronômetro de 15 minutos e cartões de teste na própria tela.
- **Área do cliente:** reservas com status, bilhete com localizador e cancelamento dentro da política.
- **Notificações:** sino com contador e avisos de reserva criada, confirmada e cancelada.
- **Painel do administrador:** métricas, cadastro de voos, alteração de preços, cancelamento de voo com estorno, reservas por voo, pagamentos e gestão de clientes (desativar, reativar e gerar senha temporária).
- **Regras de companhia aérea:** prazo de 15 minutos para pagar, cancelamento gratuito em 24 horas, vendas encerradas 2 horas antes da partida, um assento por passageiro em cada voo e nome conferido com o documento.

## API

| Método | Rota | Acesso | Descrição |
|---|---|---|---|
| `POST` | `/auth/cadastro`, `/auth/entrar`, `/auth/sair` | público | Conta e sessão |
| `GET`, `PATCH` | `/auth/eu`, `/auth/eu/foto` | cliente | Perfil e foto |
| `POST` | `/auth/senha`, `/auth/encerrar-conta` | cliente | Trocar senha e encerrar conta |
| `GET`, `POST` | `/usuarios`, `/usuarios/{id}/desativar`, `/usuarios/{id}/reativar`, `/usuarios/{id}/senha-temporaria` | admin | Gestão de clientes |
| `GET` | `/voos`, `/voos/{id}` | público | Voos à venda e mapa de assentos |
| `POST`, `PATCH` | `/voos`, `/voos/{id}`, `/voos/{id}/cancelar` | admin | Cadastrar, alterar preço e cancelar voo |
| `POST`, `GET` | `/reservas`, `/reservas/{id}`, `/reservas/{id}/cancelar` | cliente | Reservar, consultar e cancelar |
| `POST`, `GET` | `/pagamentos/{reserva_id}` | cliente | Pagar e consultar a cobrança |
| `GET` | `/notificacoes` | cliente | Avisos da conta |

Erros: `401` sem login, `402` cartão recusado, `403` sem permissão, `404` não
encontrado, `409` conflito, `422` entrada inválida, `429` excesso de tentativas e
`503` serviço indisponível. Detalhes em [`docs/CONTRATOS.md`](docs/CONTRATOS.md).

## Como clonar e testar

Pré-requisitos: **Python 3.12+** e **Git**. Para as opções com contêiner, **Docker**
com o plugin Compose.

```bash
git clone https://github.com/EriveltonJr/reservas-aereas.git
cd reservas-aereas
```

### 1. Monólito local (etapa 2.1)

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m app.modulos.contas criar-admin admin@exemplo.com --nome "Administrador"
python -m uvicorn app.main:criar_app --factory --reload
```

No Linux ou macOS, ative o ambiente com `source .venv/bin/activate`. O
`criar-admin` pede a senha no terminal, e ela não fica salva em arquivo nenhum.

| Endereço | O que é |
|---|---|
| http://127.0.0.1:8000/ | Site ELVoo |
| http://127.0.0.1:8000/docs | Documentação interativa da API |

O banco é o arquivo `reservas.db`; para usar outro, defina `RESERVAS_DATABASE_URL`.
Para pagar, use os cartões de teste mostrados no checkout, como
`4242 4242 4242 4242`, com qualquer validade futura.

### 2. Testes automatizados

```bash
python -m pytest
```

### 3. Monólito em contêiner (etapa 2.2)

```bash
docker compose up -d --build
docker compose exec api python -m app.modulos.contas criar-admin admin@exemplo.com --nome "Administrador"
```

O site fica em http://127.0.0.1:8000/. Para parar e apagar os dados:
`docker compose down -v`.

### 4. Modo distribuído com processos (etapa 3.1)

Cada serviço é o mesmo programa com variáveis diferentes. Para subir só o Voos, por
exemplo:

```bash
RESERVAS_MODULOS=voos \
RESERVAS_DATABASE_URL=sqlite:///./voos.db \
RESERVAS_CHAVE_INTERNA=uma-chave-de-teste \
RESERVAS_PARES=contas=http://127.0.0.1:8001,reservas=http://127.0.0.1:8003,passageiros=http://127.0.0.1:8004,pagamentos=http://127.0.0.1:8005,notificacoes=http://127.0.0.1:8006,saga=http://127.0.0.1:8007 \
python -m uvicorn app.main:criar_app --factory --port 8002
```

Repita para os sete serviços, nas portas 8001 a 8007, com `SERVIR_SITE=1` no
Contas. A implantação real, com systemd, nginx e firewall, está no
[guia](deploy/GUIA-PROVEDOR-B.md).

### 5. Provedor A com Docker Compose (etapa 3.2)

Crie um arquivo de ambiente fora do repositório a partir do
[`.env.exemplo`](.env.exemplo), com a chave interna e o IP do Provedor B. Na VM,
ele fica em `/etc/elvoo/elvoo.env` (dono root, permissão 600). Depois prepare as
pastas dos bancos e suba:

```bash
sudo mkdir -p /var/lib/elvoo/contas /var/lib/elvoo/voos /var/lib/elvoo/reservas
sudo chown -R 1001:1001 /var/lib/elvoo/contas /var/lib/elvoo/voos /var/lib/elvoo/reservas
sudo chmod 700 /var/lib/elvoo/contas /var/lib/elvoo/voos /var/lib/elvoo/reservas
sudo docker compose --env-file /etc/elvoo/elvoo.env -f compose.aws.yml up -d --build --wait
sudo docker compose --env-file /etc/elvoo/elvoo.env -f compose.aws.yml exec contas \
  python -m app.modulos.contas criar-admin admin@exemplo.com --nome "Administrador"
```

O `--wait` só termina quando os healthchecks passam. Sem a chave,
`/interno/eventos` responde 401 nas portas 8001 a 8003. Se a versão com systemd
estiver no ar, pare-a antes com
`sudo systemctl disable --now nginx elvoo-contas elvoo-voos elvoo-reservas` e mova
cada banco para a sua pasta.

Para testar numa máquina local, as variáveis abaixo trocam os caminhos e as portas
do servidor:

| Variável | Padrão | Finalidade |
|---|---|---|
| `ELVOO_ENV_FILE` | `/etc/elvoo/elvoo.env` | Arquivo com os segredos |
| `ELVOO_DADOS` | `/var/lib/elvoo` | Pasta dos bancos |
| `ELVOO_PORTA_HTTP` | `80` | Porta do gateway |
| `ELVOO_IP_PUBLICACAO` | `0.0.0.0` | IP em que 8001 a 8003 são publicadas (`10.10.0.1` com o túnel WireGuard) |

**Firewall e simulação de queda do Provedor B.** Como o Docker publica as portas
por fora do `ufw`, use a chain `DOCKER-USER`. Para aceitar 8001 a 8003 só do
Provedor B, troque `INTERFACE_PUBLICA` pela interface de `ip route show default`:

```bash
sudo iptables -I DOCKER-USER -i INTERFACE_PUBLICA -p tcp -m conntrack --ctorigdstport 8001:8003 --ctdir ORIGINAL ! -s IP_DO_PROVEDOR_B -j DROP
```

Para simular a queda do Provedor B e restaurar depois, trocando `-I` por `-D`:

```bash
sudo iptables -I DOCKER-USER -d IP_DO_PROVEDOR_B -j DROP
sudo iptables -I DOCKER-USER -s IP_DO_PROVEDOR_B -j DROP
```

Com o Provedor B fora, o site continua no ar, `/pagamentos` e `/notificacoes`
respondem 503 amigável e o painel mostra o aviso só nos blocos afetados.

### Variáveis de ambiente

| Variável | Onde | Finalidade |
|---|---|---|
| `RESERVAS_MODULOS` | 3.1 e 3.2 | Módulos do processo, separados por vírgula; sem ela, roda o monólito |
| `RESERVAS_PARES` | 3.1 e 3.2 | Endereço dos outros módulos (`nome=url`) |
| `RESERVAS_CHAVE_INTERNA` | 3.1 e 3.2 | Chave das rotas `/interno`, igual em todos os serviços |
| `SERVIR_SITE` | 3.1 e 3.2 | Com `1`, o processo serve o site |
| `RESERVAS_DATABASE_URL` | todas | Banco SQLite do processo |
| `PROVEDOR_B_IP` | 3.2 | IP do Provedor B, usado pelo compose e pelo gateway |

## Testes automatizados

A suíte tem 110 testes. A fixture `sistema("modulo")`, em `tests/conftest.py`,
monta a aplicação só com os módulos pedidos, num SQLite temporário. Os testes do
modo distribuído ligam vários apps por um transporte HTTP em memória, sem rede real.

| Arquivo | Cobre |
|---|---|
| `test_infraestrutura.py` | Sessões, barramento, contratos e carregamento de módulos |
| `test_contas.py` / `test_conta_e_admin.py` | Cadastro, login, CSRF, perfil, foto, senha temporária, encerramento e gestão de clientes |
| `test_voos.py` / `test_reservas.py` | Voos, assentos, reservas, confirmação e cancelamento |
| `test_passageiros.py` / `test_regras_passageiro.py` | Passageiro por documento, nome conferido e um assento por voo |
| `test_pagamentos.py` | Cartões aprovados e recusados, CVV, prazo e estorno |
| `test_saga.py` / `test_notificacoes.py` | Compensações e avisos |
| `test_fluxo_completo.py` | Compra, cancelamento e expiração com todos os módulos |
| `test_distribuido.py` | Seleção de módulos, eventos entre processos, ordem, chave interna, deduplicação, retentativa, disjuntor e falha de serviço |
| `test_web.py` | Entrega do site |

## Estrutura do repositório

```
app/
├── main.py            criar_app(): monta o monólito ou um serviço distribuído
├── banco.py           engine e sessões
├── barramento.py      barramento de eventos (local e remoto)
├── distribuido.py     configuração distribuída, envio de eventos, retentativa e disjuntor
├── interno.py         rotas /interno e verificação da chave
├── clientes.py        clientes HTTP de autenticação, passageiros e perfis
├── contratos.py       container e contratos entre módulos
├── eventos.py         eventos de domínio
├── politicas.py       regras da companhia (prazos e limites)
├── seguranca.py       senhas, sessão, permissões e cabeçalhos
├── modulos/           contas, voos, reservas, passageiros, pagamentos, notificacoes, saga
└── web/               site ELVoo
deploy/
├── GUIA-PROVEDOR-B.md        implantação, checagem, teste de falha e WireGuard
├── nginx.conf.exemplo        gateway da etapa 3.1
├── nginx/elvoo.conf.template gateway da etapa 3.2
└── servicos/                 unidades systemd da etapa 3.1
docs/CONTRATOS.md
tests/
Dockerfile · docker-compose.yml · compose.aws.yml · .env.exemplo
```

## Referências

- BRASIL. Lei nº 13.709, de 14 de agosto de 2018 (LGPD), art. 6º, III.
  <https://planalto.gov.br/ccivil_03/_ato2015-2018/2018/lei/L13709compilado.htm>
- GARCIA-MOLINA, H.; SALEM, K. **Sagas**. Princeton University, TR-070-87, 1987 (ACM SIGMOD 1987).
  <https://www.cs.princeton.edu/research/techreps/598>
- RICHARDSON, C. **Pattern: Database per service**. microservices.io.
  <https://microservices.io/patterns/data/database-per-service>
- RICHARDSON, C. **Microservices Patterns**. Manning, 2018.
- AWS. **Well-Architected Framework**, REL05-BP03 Control and limit retry calls.
  <https://docs.aws.amazon.com/wellarchitected/latest/framework/rel05-bp03.md>
- CHANDRAMOULI, R. **Security Strategies for Microservices-based Application Systems**. NIST SP 800-204, 2019.
  <https://doi.org/10.6028/NIST.SP.800-204>
- PCI SECURITY STANDARDS COUNCIL. **How do I reduce the scope of a PCI DSS assessment?**
  <https://www.pcisecuritystandards.org/faq/articles/Frequently_Asked_Question/How-do-I-reduce-the-scope-of-a-PCI-DSS-assessment>
- EVANS, E. **Domain-Driven Design**. Addison-Wesley, 2003.
- FOWLER, M. **MonolithFirst**. martinfowler.com, 2015.
