#!/usr/bin/env bash
awk -F, 'NR>1 { b=int($1/60); n[b]++; c[b]+=$2; if ($2>m[b]) m[b]=$2; u[b]+=$3 } END { print "minuto,cpu_media,cpu_max,mem_media_mb"; for (b in n) printf "%d,%.1f,%.1f,%.0f\n", b*60, c[b]/n[b], m[b], u[b]/n[b] }' /tmp/recursos_3.2.csv | sort -t, -k1 -n
echo "---"
awk -F, 'NR>1 { b=int($1/60); k=b","$2; n[k]++; c[k]+=$3; if ($3>m[k]) m[k]=$3; u[k]+=$4 } END { print "minuto,servico,cpu_media,cpu_max,mem_media_mb"; for (k in n) { split(k,p,","); printf "%d,%s,%.1f,%.1f,%.0f\n", p[1]*60, p[2], c[k]/n[k], m[k], u[k]/n[k] } }' /tmp/containers_3.2.csv | sort -t, -k1,1n -k2,2
