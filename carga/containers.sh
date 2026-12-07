#!/usr/bin/env bash
set -u
saida="${1:?uso: containers.sh arquivo.csv}"
echo "instante,servico,cpu_pct,mem_mb" > "$saida"
while true; do
  agora=$(date +%s)
  sudo docker stats --no-stream --format '{{.Name}},{{.CPUPerc}},{{.MemUsage}}' | awk -F, -v t="$agora" '{
    split($3, m, " / "); v=m[1]; gsub(/MiB/,"",v); if (v ~ /GiB/) {gsub(/GiB/,"",v); v=v*1024}; gsub(/%/,"",$2);
    printf "%s,%s,%s,%s\n", t, $1, $2, v }' >> "$saida"
done
