# Benchmark de carga

Gerador em Python (httpx assíncrono) com três cenários: leitura, login e compra. Cargas de 1, 10, 50, 100 e 200 usuários simultâneos, 2 repetições de 20 s por combinação, 3 s de aquecimento descartados.

Arquivos:

| Arquivo | Onde roda | Função |
|---|---|---|
| carga.py | geradora | gera a carga e grava resultados por rodada (JSON e CSV) |
| iniciar.sh | geradora | pede o login do admin, roda um teste de fumaça e inicia a matriz em segundo plano |
| rodar.sh | geradora | roda a matriz completa de uma etapa |
| matriz2.sh | geradora | matriz usada nos resultados: pausa de 1 s, login até 10 usuários e parada automática acima de 5% de erro |
| resumo_runs.py | geradora | imprime uma linha por rodada |
| recursos.sh | servidor | CPU e memória da VM, 1 s |
| containers.sh | servidor (3.2) | CPU e memória por contêiner |
| servicos.sh | servidor (3.1) | CPU e memória por unidade systemd |
| resumo_rec.sh | servidor | resume os CSV de recursos por minuto |
| analisar.py | qualquer | gera tabelas LaTeX e figuras a partir dos JSON |

Uso na geradora:

```bash
ssh -t -i CHAVE.pem ubuntu@IP_GERADORA 'bash ~/carga/iniciar.sh ETAPA http://IP_DO_SISTEMA'
```

A senha do administrador é digitada na hora e fica só na memória do processo.
