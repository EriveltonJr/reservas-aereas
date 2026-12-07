#!/usr/bin/env bash
set -u
saida="${1:?uso: recursos.sh arquivo.csv}"
echo "instante,cpu_pct,mem_usada_mb,mem_total_mb" > "$saida"
ler() { awk '/^cpu /{print $2+$3+$4+$7+$8, $2+$3+$4+$5+$6+$7+$8}' /proc/stat; }
read a1 t1 < <(ler)
while true; do
  sleep 1
  read a2 t2 < <(ler)
  cpu=$(awk -v a="$((a2-a1))" -v t="$((t2-t1))" 'BEGIN{ if (t>0) printf "%.1f", 100*a/t; else print 0 }')
  mem=$(free -m | awk '/^Mem:/{print $3","$2}')
  echo "$(date +%s),$cpu,$mem" >> "$saida"
  a1=$a2; t1=$t2
done
