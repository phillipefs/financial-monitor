# Financial Monitor

Dashboard estatico para acompanhar sinais de mercado com RSI semanal/mensal, drawdowns historicos e CAGR.

O projeto foi desenhado para rodar sem servidor: um script Python coleta os dados, gera `dashboard.html` e um workflow do GitHub Actions publica o resultado no GitHub Pages em uma agenda diaria.

## Visao Geral

O monitor combina tres blocos principais:

- RSI de ativos globais, criptomoedas, acoes dos EUA, acoes brasileiras e cambio.
- Classificacao de sinais em `UltraBuy`, `Buy`, `Neutral` e `Sell`.
- Drawdown historico, zonas P75/P90/P95, CAGR e backtest de RSI por ativo (cripto via CoinMetrics, demais via Yahoo Finance).
- TOTAL2 e TOTAL3 (mercado cripto sem BTC e sem BTC/ETH) montados com o total do CoinMarketCap menos as caps de BTC e ETH do CoinMetrics.

O arquivo final e um HTML estatico, pronto para abrir no navegador ou publicar no GitHub Pages.

## Estrutura

```text
.
|-- .agents/skills/                   # Fonte unica das skills compartilhadas
|-- .codex/skills/                    # Copia para Codex (feita a mao)
|-- .claude/skills/                   # Copia para Claude Code (so o SKILL.md)
|-- .github/workflows/_dashboard-pipeline.yml               # Pipeline compartilhado (reutilizavel)
|-- .github/workflows/update-dashboard.yml                   # Agenda diaria: fundamentos estaticos
|-- .github/workflows/update-dashboard-with-fundamentals.yml # Mensal e sob demanda: atualiza tambem os fundamentos
|-- br_history/                       # Historico diario da B3 e rendimentos de FIIs (ver br_history/README.md)
|-- database/                         # Pacote versionado do historico da B3
|-- docs/                             # Documentacao por area (fontes de dados, Drawdown Map, backtest, matriz)
|-- fundamentals/                     # Classificacao Fundamentals (metodologia v1.2 congelada)
|-- fundamentals.json                 # Ultimo snapshot valido de Fundamentals (lido pelo gerador)
|-- profitability/                    # Profitability: rentabilidade historica e entradas P90/P95 (metodologia versionada)
|-- risk/                             # Indicador Risk (RiskD1/RiskW1)
|-- AGENTS.md                         # Instrucoes do projeto para agentes (Codex e Claude Code)
|-- CLAUDE.md                         # Importa o AGENTS.md para o Claude Code
|-- drawdown_anchors.json             # Inicio registrado de cada historico de drawdown
|-- finance_stocks.py                 # Ativos, calculo de RSI e sinais
|-- onchain.py                        # CoinMetrics: historico de preco de cripto (e MVRV, fora do dashboard)
|-- generate_dashboard.py             # Gera dashboard.html
|-- dashboard.html                    # Saida gerada localmente
|-- requirements.txt                  # Dependencias Python
|-- snapshot_history.json             # Historico versionado de KPIs
`-- signal_history.json               # Historico versionado de sinais
```

## Requisitos

- Python 3.11+
- Acesso de rede ao Yahoo Finance, CoinMetrics e CoinMarketCap (e ao BCB para o CDI, so informativo)

Instale as dependencias:

```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```

## Uso Local

Gere o dashboard:

```bash
python generate_dashboard.py
```

Por padrao, a execucao local le os historicos versionados, mas nao grava
`snapshot_history.json` nem `signal_history.json`. Isso evita conflito com os
commits automaticos do GitHub Actions. Para gravar historicos localmente:

```bash
FM_PERSIST_HISTORY=1 python generate_dashboard.py
```

Abra o arquivo gerado:

```text
dashboard.html
```

Os scripts auxiliares tambem podem ser executados separadamente:

```bash
python finance_stocks.py
python onchain.py
```

## GitHub Pages

Os passos do dashboard ficam uma unica vez em `.github/workflows/_dashboard-pipeline.yml` (workflow reutilizavel). `.github/workflows/update-dashboard.yml` chama esse pipeline na agenda, em push e manualmente, sempre com os fundamentos estaticos (le o `fundamentals.json` versionado). O pipeline executa:

1. checkout do repositorio;
2. instalacao do Python e dependencias;
3. execucao de `generate_dashboard.py`;
4. commit de `snapshot_history.json` e `signal_history.json` quando houver mudanca;
5. copia de `dashboard.html` para `_site/index.html` e `_site/dashboard.html`;
6. publicacao no GitHub Pages.

Agenda configurada no GitHub Actions:

```yaml
- cron: "7 11 * * 1-5"  # seg-sex 08:07 BRT
- cron: "7 11 * * 6,0"  # sab-dom 08:07 BRT
```

Ou seja, uma execucao por dia as 08:07 BRT, inclusive no fim de semana. Os horarios extras de dias uteis (12:07, 15:07 e 18:07 BRT) estao comentados no workflow. A fonte da verdade e `.github/workflows/update-dashboard.yml`.

O cron do GitHub usa UTC. Os minutos foram deslocados para `:07` para reduzir congestionamento no topo da hora. O GitHub pode iniciar execucoes agendadas com horas de atraso; isso e esperado.

Tambem da para rodar manualmente pelo `workflow_dispatch`, e todo push em `main` ou `master` roda o workflow e publica o dashboard.

Para ativar a publicacao:

1. No GitHub, abra `Settings`.
2. Va em `Pages`.
3. Em `Build and deployment`, selecione `GitHub Actions` como source.
4. Rode o workflow manualmente em `Actions > Update dashboard > Run workflow`.

Depois do primeiro deploy, o site ficara disponivel na URL do GitHub Pages do repositorio.

## Profitability

A aba `Profitability` compara o retorno histórico para o acionista, não o lucro contábil. `Historical Profitability` ordena pelo retorno anualizado de **comprar uma vez e manter** na janela do grupo. O ranking e os CAGRs de 5/10 anos usam os mesmos preços, semanas e última cotação do Drawdown Map. As telas mostram uma casa decimal; as posições usam a precisão integral. A mediana das compras semanais fica nos detalhes e não define a posição. `Both Markets` mostra Brasil e EUA separados, em % a.a., sem conversão cambial.

Em **History → Overall**, compare todos os ativos elegíveis de cada mercado no mesmo prazo: `10Y CAGR` por padrão, ou `5Y CAGR`. Quem não tem a janela escolhida continua visível, sem posição. Esse ranking não altera os selos: `Elite (balanced)` exige percentil de score equilibrado ≥90 no mercado e grupo de histórico de origem (Consolidated ou Established) **e** vantagem mediana de 5 anos positiva sobre o índice local.

`Beat index · 2 × 5Y` conta em quantos dos dois quinquênios consecutivos da última década a ação superou o Ibovespa ou o SPY nas mesmas semanas. O detalhe mostra as duas comparações e a menor margem. Em **Filters → Beat index 2/2**, só ficam os que venceram nos dois períodos, sem recalcular posições. É consistência passada do retorno, não um atestado de qualidade da empresa.

`Entry Performance` mostra, para P90 ou P95, **1Y, 3Y e 5Y lado a lado**: média anual, média total e número de entradas concluídas. São os valores de `Historical → Results → Walk-Forward → Close Below` do Drawdown Map; `Open matching Results` abre essa configuração. `Compare` compara P90/P95 no horizonte selecionado. O retorno médio observado não é uma previsão. A aba preserva os selos de saída e risco, os avisos de amostra pequena e `Clear filters`. Veja a [metodologia e validação](profitability/README.md).

`Without the best entry` mostra a média anual ao retirar **uma** melhor operação naquele horizonte. Se há apenas uma operação concluída, não há média restante. Quando apenas um sinal ocorreu em cada zona e foi na mesma semana, o detalhe informa que P90 e P95 não são duas observações distintas.

```powershell
python -m unittest profitability.test_profitability
python -m profitability.audit dashboard.html <pasta-fora-do-repo> --cdi
python -m profitability.diagnostics dashboard.html <pasta-fora-do-repo>
```

## Fundamentals

A coluna `Fundamentals` (grupo Strategy, antes de Priority) mostra a qualidade financeira de 1 a 5 estrelas, calculada so com demonstracoes e dados regulatorios oficiais (CVM, SEC EDGAR, BCB IF.data), sem preco, valuation ou analise tecnica. Nesta copia a candidata e a v1.2.3; o baseline v1.2 continua congelado na tag `fundamentals-v1.2`. As mudancas posteriores ficam juntas em `fundamentals/methodology_revisions.json`; o manifesto ativo `fundamentals/freeze/runtime_candidate.json` verifica versao, especificacoes, codigo e extratos documentais. Os JSON anteriores ate v1.2 sao lidos pelos modelos, pela validacao historica ou pelo freeze original. Um resultado de outra versao nunca e reetiquetado como uma nota nova.

- A v1.2.1 conserva os pesos, ancoras e tetos. O indicador de emissao usa fluxos em dinheiro, nao variacao da quantidade de acoes. Para corretoras, a cobertura minima por entidade e vinculante; o agregado e informativo. As classificacoes podem mudar por correcao de contas, periodos, perimetros ou lacunas documentais.
- **Financiamento (T4b, v1.2.3):** FCF historico negativo e disponibilidades que cobrem menos de dois anos do deficit apos capex geram um aviso de possivel necessidade de financiamento. Se nao houver evidencia suficiente, o aviso diz isso; nenhum deles limita a nota. O detalhe usa CFO reportado menos todo o capex, sem descontar novamente a SBC nao monetaria. A SBC permanece no FCF economico e na liquidez pontuada; os outros indicadores e tetos nao mudam. Na v1.2.2, esse mesmo criterio ainda impunha um teto de duas estrelas.
- **Validacao:** a replicacao historica da v1.1.1 mostrou ordenacao de risco, nao equivalencia entre mercados/modelos, nem validacao independente da v1.2.1. Na classe 5 estrelas houve 51 eventos adversos em 361 observacoes (14,13%; limite superior Wilson 95% de 18,10%, acima de 13,6%). Spearman com ROIC futuro: 0,5725, abaixo do alvo 0,609. Selecao, sobrevivencia, censura, revisoes e observacoes sobrepostas limitam a generalizacao. A coorte prospectiva selada em 26/12/2026 pertence a versao original; seus horizontes e criterios nao foram alterados. Uma reconciliacao contabil nao e um teste preditivo.

- `update-dashboard-with-fundamentals.yml`: dia 1 do mes as 09:17 UTC (06:17 BRT) e `workflow_dispatch`. O candidato validado so e confirmado no remoto depois de verificar o HEAD da branch: o JSON e a tabela de CPI entram em um unico commit `[skip ci]`, sem rebase sobre uma atualizacao concorrente. O grupo `pages` serializa este ciclo com o dashboard diario, que pode aguardar o refresh terminar. Secret ausente, rejeicao ou conflito deixam o job de refresh vermelho; o mesmo pipeline do dashboard ainda tenta publicar a partir da branch, nunca do candidato descartado. O resumo de Pages identifica o commit e o blob realmente usados. O workflow convencional nao atualiza Fundamentals.
- O cache `fundamentals-sources-v2-<run>-<attempt>` (90 dias) so e enviado apos validacao, montagem de inventario e confirmacao do commit. Restore exige o workflow, repositorio, branch, tentativa e job produtor corretos, SHA e digest do artefato, inventario e hashes dos arquivos, mesma publicacao/CPI e configuracao do universo. Ausente, expirado, legado ou invalido: reconstrucao limpa; nao ha restore parcial. O recibo identifica tambem os pacotes SEC por empresa e os caches IF.data presentes ao fim do build, mas nao arquiva essas respostas volateis. O cache nao e um backup historico integral.
- Coleta: CVM verifica os metadados de arquivos anuais; SEC recompila os trimestres filtrados quando muda o conjunto de CIKs. Alem dos trimestres novos, cada refresh reconsulta por HEAD os quatro trimestres guardados mais recentes e ate oito antigos em rotacao (revisoes antigas podem demorar varios ciclos). Last-Modified, ETag e tamanho sao do arquivo de origem, nao do ZIP filtrado. Se os metadados sinalizarem mudanca, compara o SHA-256 do ZIP completo: nova versao do arquivo nao significa necessariamente revisao contabil. HTTP 403/429/5xx nao significa ausencia. No IF.data so uma resposta OData valida com `value: []` comprova zero linhas.
- A tabela de inflacao (`fundamentals/cpi_monthly.json`) vem das agencias que publicam as series (BLS, Eurostat, BCB, DGBAS, Banco Mundial; `fundamentals/cpi_official.py`); se uma fonte falhar, a tabela atual e mantida.
- Ativo novo: o modelo da empresa (banco, seguradora, holding, `na`...) e a identidade (CNPJ, CIK) vao em `fundamentals/overrides.json`, que depois e selado com `python -m br_history.workflow fundamentals-seal`. O passo a passo esta no skill `add-asset` (secao 1b).
- Requer o secret `FM_SEC_USER_AGENT` (`<aplicacao> <e-mail de contato>`, exigencia de acesso justo da SEC; enviado so a sec.gov).
- Localmente: `python -m fundamentals.pipeline refresh`. `--offline` pula a sincronizacao principal; leitores podem precisar de documentos ainda ausentes. `--dry-run` nao substitui o JSON publicado, mas ainda escreve candidato, relatorio e caches. Para reproducao, use uma copia isolada com os insumos do corte.
- O dashboard le apenas `fundamentals.json`: nao precisa de `.cache/fundamentals`. Os subdiretorios `raw`, `work` e `out` sao recriados no refresh. Depois de apagar o cache, um refresh offline exige restaurar os insumos; o online pode reconstruir o store. Com os insumos preparados, `python -m fundamentals.run12 selfcheck`, `g3full` e `determinism` (subcomandos do mesmo modulo) validam o motor.

## Configuracao de Cache

O `yfinance` usa cache local para timezone/cookies. O projeto nao grava esse cache no repositorio.

Por padrao:

- no GitHub Actions, usa `RUNNER_TEMP`;
- localmente, usa a pasta temporaria do sistema;
- se necessario, defina `YFINANCE_CACHE_DIR`.

Exemplo:

```bash
YFINANCE_CACHE_DIR=/tmp/yfinance-cache python generate_dashboard.py
```

## Codex e Claude Code

O projeto usa uma estrutura de skills compartilhadas para evitar duplicacao entre Codex e Claude Code:

- `.agents/skills/` e a fonte oficial.
- `.codex/skills/` e a copia lida pelo Codex.
- `.claude/skills/` e a copia lida pelo Claude Code.
- `AGENTS.md` guarda as instrucoes do projeto para os agentes; o `CLAUDE.md` so importa o `AGENTS.md`.
- `docs/` detalha cada area; o `AGENTS.md` aponta qual ler antes de mexer em cada uma.

Edite skills somente em `.agents/skills/` e copie a mao (o script de sincronizacao foi removido):

```bash
cp .agents/skills/<nome>/SKILL.md .claude/skills/<nome>/
cp -r .agents/skills/<nome>/. .codex/skills/<nome>/
diff -r .agents/skills/<nome> .codex/skills/<nome>
```

O arquivo local `.claude/settings.local.json` fica fora do Git.

## Fontes de Dados

- Yahoo Finance via `yfinance`
- CoinMetrics Community API
- CoinMarketCap: endpoint publico e sem chave dos graficos do site (`data-api/v3/global-metrics`), nao documentado. A API oficial so oferece esse historico em planos pagos.

## Observacoes

Este projeto e uma ferramenta pessoal de monitoramento e pesquisa. Ele nao constitui recomendacao financeira. Os dados dependem da disponibilidade das APIs externas e podem falhar temporariamente por rede, rate limit ou indisponibilidade dos provedores.
