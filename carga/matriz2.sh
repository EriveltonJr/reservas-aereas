#!/usr/bin/env bash
set -u
etapa="$1"; url="$2"
read -r -p "E-mail do admin: " ELVOO_ADMIN_EMAIL
read -r -s -p "Senha do admin: " ELVOO_ADMIN_SENHA; echo
export ELVOO_ADMIN_EMAIL ELVOO_ADMIN_SENHA
cd ~/carga
log="rodar_$etapa.log"; : > "$log"
rodar() {
  cenario="$1"; shift
  for u in "$@"; do for r in 1 2; do
    linha=$(python3 carga.py --url "$url" --cenario "$cenario" --usuarios "$u" --duracao 20 --aquecimento 3 --pausa 1000 --rotulo "$etapa" --repeticao "$r" --saida "resultados_$etapa" 2>&1 | tail -n 1)
    echo "$linha" | tee -a "$log"
    req=$(echo "$linha" | sed -nE 's/^[^:]+: ([0-9]+) req.*/\1/p')
    erro=$(echo "$linha" | sed -nE 's/.*erros ([0-9.]+)%.*/\1/p')
    if [ -z "$req" ] || [ "$req" = 0 ] || awk -v e="${erro:-100}" 'BEGIN{exit !(e>5)}'; then
      echo "PARADA: erro acima de 5% ou rodada sem requisições" | tee -a "$log"; echo FIM | tee -a "$log"; read -r -p "Enter para sair"; exit 1
    fi
    sleep 5
  done; done
}
rodar leitura 1 10 50 100
rodar login 1 5 10
rodar compra 1 10 50 100
echo FIM | tee -a "$log"
read -r -p "Enter para sair"
