import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ORDEM_ETAPAS = ["2.1", "2.2", "3.1", "3.2"]
NOMES = {"leitura": "Leitura (listar voos)", "login": "Autenticação", "compra": "Compra (reserva e pagamento)"}


def carregar(pasta: Path) -> dict:
    dados = defaultdict(list)
    for arquivo in sorted(pasta.glob("*.json")):
        meta = json.loads(arquivo.read_text(encoding="utf-8"))
        chave = (meta["cenario"], meta["rotulo"], meta["usuarios"])
        dados[chave].append(meta["resumo"]["TOTAL"])
    return dados


def agregar(rodadas: list[dict], campo: str) -> tuple[float, float]:
    valores = [r[campo] for r in rodadas]
    media = statistics.fmean(valores)
    desvio = statistics.stdev(valores) if len(valores) > 1 else 0.0
    return media, desvio


def tabela_latex(dados: dict, cenario: str, saida: Path) -> None:
    etapas = sorted({e for (c, e, _) in dados if c == cenario}, key=ORDEM_ETAPAS.index)
    usuarios = sorted({u for (c, _, u) in dados if c == cenario})
    linhas = [
        "\\begin{table}[ht]",
        "\\centering",
        f"\\caption{{{NOMES[cenario]}: vazão, latência e erros (média de repetições $\\pm$ desvio-padrão).}}",
        f"\\label{{tab:{cenario}}}",
        "\\small",
        "\\begin{tabular}{llrrrr}",
        "\\hline",
        "Etapa & Usuários & Vazão (req/s) & p50 (ms) & p95 (ms) & Erros (\\%) \\\\",
        "\\hline",
    ]
    for etapa in etapas:
        for u in usuarios:
            rodadas = dados.get((cenario, etapa, u))
            if not rodadas:
                continue
            v, dv = agregar(rodadas, "vazao_req_s")
            p50, _ = agregar(rodadas, "p50_ms")
            p95, dp95 = agregar(rodadas, "p95_ms")
            er, _ = agregar(rodadas, "taxa_erro_pct")
            linhas.append(f"{etapa} & {u} & {v:.1f} $\\pm$ {dv:.1f} & {p50:.1f} & {p95:.1f} $\\pm$ {dp95:.1f} & {er:.2f} \\\\")
        linhas.append("\\hline")
    linhas += ["\\end{tabular}", "\\end{table}"]
    (saida / f"tabela_{cenario}.tex").write_text("\n".join(linhas) + "\n", encoding="utf-8")


def figura(dados: dict, cenario: str, campo: str, rotulo_y: str, nome: str, saida: Path) -> None:
    etapas = sorted({e for (c, e, _) in dados if c == cenario}, key=ORDEM_ETAPAS.index)
    fig, ax = plt.subplots(figsize=(4.6, 3.1))
    for etapa in etapas:
        pontos = sorted((u, rodadas) for (c, e, u), rodadas in dados.items() if c == cenario and e == etapa)
        xs = [u for u, _ in pontos]
        medias = [agregar(r, campo)[0] for _, r in pontos]
        erros = [agregar(r, campo)[1] for _, r in pontos]
        ax.errorbar(xs, medias, yerr=erros, marker="o", capsize=3, label=f"Etapa {etapa}")
    ax.set_xlabel("Usuários simultâneos")
    ax.set_ylabel(rotulo_y)
    ax.set_xscale("log")
    ax.set_xticks(sorted({u for (c, _, u) in dados if c == cenario}))
    ax.get_xaxis().set_major_formatter(matplotlib.ticker.ScalarFormatter())
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(saida / f"{nome}_{cenario}.pdf")
    fig.savefig(saida / f"{nome}_{cenario}.png", dpi=200)
    plt.close(fig)


def main() -> int:
    pasta = Path(sys.argv[1] if len(sys.argv) > 1 else "resultados")
    saida = Path(sys.argv[2] if len(sys.argv) > 2 else "analise")
    saida.mkdir(parents=True, exist_ok=True)
    dados = carregar(pasta)
    if not dados:
        print("Nenhum resultado em", pasta, file=sys.stderr)
        return 1
    for cenario in sorted({c for (c, _, _) in dados}):
        tabela_latex(dados, cenario, saida)
        figura(dados, cenario, "vazao_req_s", "Vazão (req/s)", "vazao", saida)
        figura(dados, cenario, "p95_ms", "Latência p95 (ms)", "p95", saida)
    print("Arquivos em", saida)
    return 0


if __name__ == "__main__":
    sys.exit(main())
