#!/usr/bin/env bash
set -u
etapa="${1:?uso: rodar.sh ETAPA URL}"
url="${2:?uso: rodar.sh ETAPA URL}"
cargas="${CARGAS:-1 10 50 100 200}"
for c in leitura login compra; do for u in $cargas; do for r in 1 2; do
  python3 carga.py --url "$url" --cenario $c --usuarios $u --duracao 20 --aquecimento 3 --rotulo "$etapa" --repeticao $r --saida "resultados_$etapa"
  sleep 3
done; done; done
echo FIM
