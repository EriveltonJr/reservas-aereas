#!/usr/bin/env bash
set -u
saida="${1:?uso: servicos.sh arquivo.csv}"
unidades="${UNIDADES:-elvoo-contas elvoo-voos elvoo-reservas nginx}"
base="${CGBASE:-/sys/fs/cgroup/system.slice}"
echo "instante,servico,cpu_pct,mem_mb" > "$saida"
declare -A ant
medir() {
  local u=$1 ticks=0 rss=0 p
  for p in $(cat "$base/$u.service/cgroup.procs" 2>/dev/null); do
    if [ -r "/proc/$p/stat" ]; then
      read -r -a f < <(sed 's/^[0-9]* (.*) //' "/proc/$p/stat")
      ticks=$((ticks + f[11] + f[12]))
      rss=$((rss + $(awk '/^VmRSS/{print $2}' "/proc/$p/status" 2>/dev/null || echo 0)))
    fi
  done
  echo "$ticks $rss"
}
for u in $unidades; do read -r t _ < <(medir "$u"); ant[$u]=$t; done
while true; do
  sleep 1
  agora=$(date +%s)
  for u in $unidades; do
    read -r t r < <(medir "$u")
    cpu=$(awk -v a="${t:-0}" -v b="${ant[$u]:-0}" 'BEGIN{ printf "%.1f", (a-b)/100*100 }')
    mem=$(awk -v r="${r:-0}" 'BEGIN{ printf "%.1f", r/1024 }')
    echo "$agora,$u,$cpu,$mem" >> "$saida"
    ant[$u]=$t
  done
done
