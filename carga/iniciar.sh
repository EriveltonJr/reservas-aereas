#!/usr/bin/env bash
set -u
etapa="${1:?uso: iniciar.sh ETAPA URL}"
url="${2:?uso: iniciar.sh ETAPA URL}"
cd "$(dirname "$0")"
read -r -p "E-mail do admin: " ELVOO_ADMIN_EMAIL
read -r -s -p "Senha do admin: " ELVOO_ADMIN_SENHA
echo
export ELVOO_ADMIN_EMAIL ELVOO_ADMIN_SENHA
if ! python3 carga.py --url "$url" --cenario compra --usuarios 5 --duracao 10 --aquecimento 2 --rotulo fumaca --saida fumaca; then
  echo "Teste de fumaca falhou. A matriz nao foi iniciada."
  exit 1
fi
if [ "${SO_FUMACA:-0}" = "1" ]; then
  echo "Fumaca ok."
  exit 0
fi
setsid nohup ./rodar.sh "$etapa" "$url" > "rodar_$etapa.log" 2>&1 < /dev/null &
echo "Matriz da etapa $etapa iniciada. Acompanhe com: tail -f ~/carga/rodar_$etapa.log"
