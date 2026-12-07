# Benchmark de carga: etapas 3.1 e 3.2

Experimento que mede vazão e latência do ELVoo sob acessos simultâneos nas duas
arquiteturas distribuídas do projeto: a etapa **3.1** (serviços com systemd, sem
contêineres) e a etapa **3.2** (os mesmos serviços em contêineres, com Docker
Compose). Os dois provedores estavam no mesmo modo em cada etapa: Provedor A na
AWS e Provedor B na Azure.

**Resultado principal:** até 50 usuários simultâneos, as duas etapas têm vazão e
latência equivalentes. Os contêineres não trouxeram custo de desempenho mensurável
na leitura nem no login. Na compra com 50 e 100 usuários, a 3.2 teve vazão maior e
latência menor, e a 3.1 teve uma rodada degradada por lentidão no Pagamentos do
Provedor B (detalhe abaixo).

## Ambiente

| Papel | Onde | Configuração |
|---|---|---|
| Sistema, Provedor A | AWS EC2 `t3.micro` (2 vCPU, 1 GB), `us-east-2a` | Ubuntu 24.04.5, Python 3.12, nginx 1.24 (3.1) ou Docker 29.10 com Compose (3.2), swap de 1 GB |
| Sistema, Provedor B | VM Linux na Azure | Passageiros, Pagamentos, Notificações e Saga |
| Gerador de carga | AWS EC2 `t3.small` (2 vCPU, 2 GB), `us-east-2a` | Na mesma VPC do Provedor A; acessa o gateway pelo IP privado |

Versão do sistema medida: o commit marcado com a tag `containers-v1`, nas duas
etapas. A 3.1 usou as unidades systemd de [`deploy/servicos/`](../deploy/servicos/),
e a 3.2 o [`compose.aws.yml`](../compose.aws.yml).

## Método

- **Ferramenta:** [`carga/carga.py`](../carga/carga.py), com `httpx` assíncrono e
  usuários virtuais em laço fechado, com **pausa de 1 s** entre as ações de cada
  usuário. Os usuários são criados antes da medição, com senha aleatória a cada execução.
- **Cenários:**

  | Cenário | Requisições | Serviços envolvidos |
  |---|---|---|
  | Leitura | `GET /voos`, `GET /voos/{id}` | Voos (A) |
  | Login | `POST /auth/entrar`, `GET /auth/eu`, `POST /auth/sair` | Contas (A) e Passageiros (B) |
  | Compra | listagem, `POST /reservas`, `POST /pagamentos/{id}`, `GET /reservas/{id}` | A e B: Voos, Reservas, Contas, Passageiros, Pagamentos, Notificações e Saga |

- **Carga:** 1, 10, 50 e 100 usuários na leitura e na compra; 1, 5 e 10 no login.
  O login verifica a senha com `scrypt`, que usa 16 MB de memória por verificação.
- **Rodadas:** 2 repetições de 20 s por combinação, depois de 3 s de aquecimento
  descartados. Ao todo, 22 rodadas por etapa.
- **Parada automática:** a matriz ([`carga/matriz2.sh`](../carga/matriz2.sh)) para
  se uma rodada passar de 5% de erro ou não fizer nenhuma requisição.
- **Métricas:** vazão (req/s), latência p50, p95 e p99 e taxa de erro (status 0 ou
  ≥ 400). CPU e memória da VM e de cada serviço foram coletadas a cada 1 s, e o
  CloudWatch confirmou a CPU e o saldo de créditos da `t3.micro`.
- **Datas (UTC):** 3.2 em 06/12/2026, das 21:22 às 21:35; 3.1 de 06/12/2026 23:58 a
  07/12/2026 00:10.

## Resultados

Média das 2 repetições; p95 em milissegundos.

| Cenário | Usuários | 3.1 vazão (req/s) | 3.1 p95 (ms) | 3.2 vazão (req/s) | 3.2 p95 (ms) |
|---|---|---|---|---|---|
| Leitura | 10 | 19,6 | 35 | 19,4 | 31 |
| Leitura | 50 | 89,3 | 209 | 90,1 | 215 |
| Leitura | 100 | 114,8 | 611 | 116,3 | 662 |
| Login | 10 | 25,9 | 171 | 25,0 | 157 |
| Compra | 10 | 30,8 | 381 | 29,7 | 382 |
| Compra | 50 | 57,0 | 2.166 | 65,6 | 1.682 |
| Compra | 100 | 44,0 (± 21,4) | 12.315 | 63,2 | 3.279 |

Nenhuma rodada passou de 1% de erro. Tabelas completas, com desvio-padrão, e figuras
estão em [`analise/`](analise/).

**Observações:**

- **Compra com 100 usuários na 3.1:** a primeira repetição teve p95 de 20,7 s e 0,69%
  de erro. O Pagamentos do Provedor B passou do tempo limite de 3 s, o Reservas fez as
  retentativas e o disjuntor abriu. O sistema continuou no ar. A segunda repetição
  foi normal (59 req/s, p95 de 3,97 s). Por isso, a média dessa linha tem desvio alto.
- **Memória do Contas:** sem limite, na 3.1, o Contas chegou a 245 MB. Na 3.2, o
  contêiner tem limite de 192 MB, e o Contas ficou entre 176 e 183 MB.
- **CPU e créditos:** a média de CPU da VM ficou entre 40% e 50% nos picos da
  matriz, e o saldo de créditos da `t3.micro` não chegou perto de zero. Os resultados
  não foram limitados por falta de crédito.
- **Primeira tentativa da 3.2** ([`resumos/3.2-tentativa1/`](resumos/3.2-tentativa1/)):
  sem pausa entre as ações e com até 200 usuários. Com 50 logins simultâneos, o
  `scrypt` estourou o limite de memória do contêiner do Contas, que foi reiniciado
  automaticamente pelo `restart: unless-stopped`. Essa tentativa não entra na
  comparação, mas registra o limite de capacidade.

## Arquivos

| Caminho | Conteúdo |
|---|---|
| [`resumos/`](resumos/) | Um JSON por rodada, com o resumo por requisição e o total |
| [`analise/`](analise/) | Tabelas LaTeX e figuras de vazão e p95, geradas pelo `analisar.py` |
| [`../carga/`](../carga/) | Gerador de carga, coletores de recursos e scripts da matriz |

Os dados brutos ficam fora do repositório, num `.zip` anexado à
[Release `benchmark-v1`](https://github.com/EriveltonJr/reservas-aereas/releases/tag/benchmark-v1):
uma linha por requisição, CPU e memória por segundo, logs da matriz e gráficos do CloudWatch.

## Como reproduzir

1. Suba o sistema numa das etapas, como no [README principal](../README.md).
2. Numa máquina Linux na mesma rede do gateway, instale `httpx` e copie a pasta
   `carga/` para `~/carga`.
3. No servidor do Provedor A, inicie os coletores:
   `carga/recursos.sh recursos.csv` e `carga/containers.sh containers.csv` (3.2) ou
   `carga/servicos.sh servicos.csv` (3.1).
4. Na máquina de carga, rode a matriz dentro de um `tmux`:
   `bash carga/matriz2.sh ETAPA http://IP_DO_GATEWAY`. O e-mail e a senha de um
   administrador são pedidos no terminal e não ficam gravados.
5. Gere tabelas e figuras: `python carga/analisar.py PASTA_DOS_JSON PASTA_DE_SAIDA`.
