import glob
import sys
import json

print("cenario,usuarios,rep,req,vazao,p50,p95,p99,erro_pct")
linhas = []
for arq in glob.glob((sys.argv[1] if len(sys.argv) > 1 else "resultados") + "/*.json"):
    m = json.load(open(arq))
    t = m["resumo"]["TOTAL"]
    linhas.append((m["cenario"], m["usuarios"], m["repeticao"], t["requisicoes"], t["vazao_req_s"], t["p50_ms"], t["p95_ms"], t["p99_ms"], t["taxa_erro_pct"]))
for l in sorted(linhas):
    print(",".join(str(x) for x in l))
