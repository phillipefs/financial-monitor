# Profitability: rentabilidade histórica e desempenho das entradas P90/P95

A aba `Profitability` (depois de `Backtest Results`) tem duas visões dos ativos brasileiros e americanos.

- O gerador calcula tudo em Python a partir das séries do Drawdown Map (`DD_DATA`) e grava o resultado em `window.PROF_DATA`.
- O navegador só desenha, filtra e ordena. Por isso um filtro visual nunca muda score, rank ou grupo de normalização.

| Visão | Pergunta | Fonte |
|---|---|---|
| Historical Profitability | Qual ativo mais multiplicou uma aplicação mantida na mesma janela? | CAGR de compra e manutenção, por mercado e grupo de histórico |
| Entry Performance | Qual foi o retorno médio após P90 ou P95 em 1, 3 e 5 anos? | Results do Drawdown Map: Historical, Walk-Forward, Close Below |

**O ranking descreve o passado e não tem capacidade preditiva demonstrada.**
- Nenhuma das visões usa fundamentos, valuation, RSI ou drawdown atual.
- Veja a seção "Evidências do diagnóstico".

## Como ler a aba atual (1.6.0)

- **Histórico:** a coluna `Buy & hold` usa a mesma janela do gráfico do Drawdown Map, inclusive a semana em andamento. Na série publicada no gráfico, a base é a última semana observada **na data de corte ou antes dela**; sem cotação na semana de corte, recuar até a anterior observada. A janela só é disponível se o início do histórico estiver até 14 dias depois do corte; nessa tolerância usa a primeira semana. A ponta final é o último preço do gráfico daquele ativo. `CAGR = (preço final / inicial)^(365,25 / dias entre as segundas-feiras da grade) − 1`. Os três CAGRs da tabela e os chips do mapa mostram uma casa decimal, mas `prof.return_rank` usa o valor **não arredondado**. Grupos de 20, 10, 5 e 3 anos e elegibilidade não mudaram. Em Both Markets há dois blocos sem conversão cambial.
- **Ranking geral:** `History → Overall` reúne as ações de todos os grupos, mas compara **o mesmo período** dentro de cada mercado: `10Y CAGR` por padrão, com opção de `5Y CAGR`. `prof.overall[anos]` usa o CAGR não arredondado do próprio mapa, com empates `1, 2, 2, 4` e o total de comparáveis. Só recebem posição ativos já elegíveis e com aquela janela; os demais continuam visíveis com motivo. Filtros não renumeram posições. As colunas aparecem sempre na ordem 10Y, 5Y. O modo é exclusivo de Historical Profitability; não altera grupos de normalização nem estatísticas de Entry Performance.
- **Consistência relativa:** `Beat index · 2 × 5Y` usa três semanas da própria ação: início da janela 10Y, início da 5Y e ponta final. Para cada trecho, comparar o CAGR não arredondado com o do índice local (Ibovespa ou SPY) **nas mesmas três semanas da grade**, todas observadas para ambos. Reutilizar o fechamento da fronteira não sobrepõe as rentabilidades. Um empate não é vitória. O detalhe apresenta os dois CAGRs de ação e índice, as diferenças em p.p./ano e a menor delas. Se faltar histórico/índice/observação ou se o ativo não for elegível, expor o motivo, nunca `0/2`. A comparação é sempre da última década, mesmo se o grupo ou a ordenação exibirem outra janela. O filtro histórico `Beat index 2/2` só esconde linhas, é limpo por `Clear filters` e não afeta Entry Performance. Não é selo, score nem indicador de solvência.
- **Clique na ação:** o detalhe identifica as semanas inicial e final da grade (não são necessariamente datas dos pregões) e avisa se a ponta usa um fechamento carregado. Para 5Y, 10Y ou 20Y, o botão abre a janela correspondente do mapa, inclusive no Overall. A mediana das compras semanais, o score equilibrado e os selos continuam usando semanas completas; uma cotação carregada nunca passa a ser uma execução ou saída nos Results.
- **Entradas:** o modo de uma zona mostra, lado a lado em 1Y, 3Y e 5Y, **média anual, média total e amostra concluída**; em Compare, as zonas ficam lado a lado no horizonte em foco. É o estudo *Historical → Results → Walk-Forward → Close Below*. Para fator `F = fechamento de saída / preço de execução`, calcular para cada operação `total = F − 1` e `anual = F^(1/H) − 1` usando H nominal de 1, 3 ou 5 anos. Tirar a média aritmética de cada coluna **depois**; nunca anualizar a média total nem usar a mediana. `vs any week` é a diferença das **médias anuais** nos mesmos período, execução e horizonte. Uma execução/saída ausente não vira retorno zero. A célula mostra `n`; `Entries` mostra concluídas/execuções, e a frequência conta os sinais por década entre a primeira e a última semana elegível. Os cálculos por dias reais e as medianas do conjunto dos scores permanecem nos detalhes técnicos, sem influenciar as médias.
- **Paridade:** o diagnóstico compara os CAGRs fixos de 5/10 anos de **cada mapa** e as três colunas de **cada ativo da aba** com `makeView` executado em Node, inclusive janelas indisponíveis. Reconstrói as posições com o CAGR bruto do gráfico. Separadamente, `strat.z[zona].d[H].map` e `strat.ref.d[H].map` são confrontados com o estudo dos Results: média anual/total, acertos, amostra, vantagem, frequência, faltas e pior perda de 5Y. `Open matching Results` seleciona Histórico, Walk-Forward e Close Below; execução teórica, In-Sample e outras janelas são estudos diferentes.
- **Sensibilidade das entradas:** para cada zona/horizonte, `map.without_best` é a média anual do mesmo conjunto do Results, retirando uma única operação de maior retorno. Com uma só operação retorna `null` (evidência insuficiente), não zero. Uma média positiva que passa a negativa é sinalizada. `only_signal` permite identificar o caso em que P90 e P95 têm um único sinal na mesma semana. As médias originais não mudam. O diagnóstico confronta a retirada com as operações individuais do JavaScript e confere os dois quinquênios por uma junção independente das séries por data.
- **Saída da zona:** congelar a linha de preço no sinal (`máxima no sinal × (1 + linha/100)`). Contar as semanas até o primeiro fechamento estritamente acima dela. Igualdade não é saída. Profundidade é a distância máxima abaixo dessa linha em pontos percentuais da máxima do sinal. Não reiniciar o estudo em um novo cruzamento antes do próximo sinal do Drawdown Map.
- **Amostra de saída:** usar a mesma janela de 52 semanas em qualquer horizonte de retorno. Exigir execução e semana final observadas, ≥90% do caminho e nenhum buraco até a primeira saída (ou até 52 semanas sem saída). Separar sinais iniciais já abaixo, ainda sem um ano e perdidos por dados. Quem não saiu continua no denominador; se a mediana for censurada, não a substituir por uma duração. Para classificação, exigir dados não críticos, ≥90% da fase de sinais observada e ≥90% dos candidatos maduros mensuráveis. Os mínimos de 5 (provisório) e 10 (elegível) são da amostra de saída, não da amostra de retorno.
- **Fast Zone Exit (P90/P95):** mediana ≤4 semanas e ≥70% saíram em até 13 semanas. **Prolonged P95 Drop (só P95):** em ao menos dois episódios **e** ≥25% dos mensuráveis, levou ≥13 semanas para sair e caiu ≥10 p.p. além do P95 durante o mesmo período abaixo. Os selos antigos continuam com os mesmos cálculos: tempo até ganhar +10%, perdas desde o preço de compra em 5Y e vantagem sobre qualquer semana; não são medidas de saída. O alerta independente de perda extrema continua visível.
- `Filters` reúne os controles secundários; `Clear filters` limpa busca, setor, selos, mínimos e `Eligible only` de todas as visões/modos sem alterar mercado, grupo, visão, horizonte, zona nem ordem. A ajuda e o resumo do ativo abrem na visão corrente; a evidência técnica fica recolhida.

**Correção 1.4.0 → 1.4.1 no mesmo snapshot:** BMEB4 mostrava +25,30% na tabela, encerrando em 23/12/2026 e começando no primeiro pregão observado dentro da janela. O mapa usava as semanas de 18/12/2006 e 28/12/2026: de 0,5628 a 52,55 em 7.315 dias de grade, +25,4227% a.a., exibido como **+25,4%**. Também havia 7 chips de 5Y e 1 de 10Y que não batiam com o CAGR da própria janela: o gerador usava preços com outra precisão. Com os mesmos preços e a nova base, 43 das 189 posições mudaram; scores, episódios e selos não mudaram.

**Evidência anterior (1.2.0 → 1.3.0):** 189 scores e posições reproduzidos para os 203 ativos, com a elegibilidade publicada; zero divergências. Nos 20+ anos, os líderes por retorno mediano de 5Y eram UNIP6 e NVDA; EQTL3 e TDG lideravam por score. Apenas 8 ações BR e 7 US tinham 5+ episódios P95 mensuráveis para os selos de saída; só uma tinha 10+. Os números não são mínimos de cobertura do painel. As descrições de layout/ordenação 1.1.x abaixo são históricas.

Na auditoria de 1.3.0, `Fast Zone Exit` teve 11 concessões elegíveis e 38 provisórias (por ativo × zona). Ao retirar um episódio de cada vez, 10 das 11 elegíveis e 22 das 38 provisórias conservaram o selo em todas as retiradas, não necessariamente no mesmo nível. A única concessão de `Prolonged P95 Drop` foi provisória: uma retirada deixa a amostra abaixo de cinco. Sem esse selo **não** significa baixo risco.

## Arquivos

| Arquivo | Papel |
|---|---|
| `config.json` | Metodologia versionada (1.6.0, com o histórico em `revisions`): universo, benchmarks, grupos, janelas, pesos, mínimos, regras de dados e limites dos selos. |
| `series.py` | Grade semanal do payload: semanas completas (`nc`), observadas (`obs`), datas das sessões (`od`/`sd`). |
| `walkforward.py` | Espelho em Python do CAGR do gráfico (`windowStart`/`makeView`) e do motor Walk-Forward do navegador (`wfLines`, `detect`, `realFill`). |
| `stats.py` | CAGR, mediana, quantil, MAE, percentil com empates, períodos não sobrepostos. |
| `engine.py` | Estatísticas por ativo, estatísticas das entradas por horizonte, normalização, scores, posição combinada (Both Markets), selos, códigos de motivo e o payload (`build`). |
| `cdi.py` | CDI diário do BCB (SGS 12), só informativo. |
| `parity.py`, `parity.cjs` | Rodam o `DRAWDOWN_SCRIPT` no node e comparam as entradas com o espelho. |
| `audit.py` | Relatório de evidências e testes de sensibilidade. |
| `diagnostics.py`, `dd_study.cjs` | Diagnóstico reproduzível (dezembro de 2026): situação do Strategy, matriz de episódios, comparação com o Results do Drawdown Map, reconciliação, reconstrução independente, selos, validação fora da amostra e, desde a 1.1.1, a integridade do conjunto dos scores (`score_set`). |
| `test_profitability.py` | Testes com respostas conhecidas. |

## Convenções

- **Preços:** as séries ajustadas do Drawdown Map (proventos e desdobramentos; o arquivo revisado da B3 para os ativos aprovados). Nenhum provento é somado de novo, porque o retorno sai só do preço ajustado.
- **Semanas:** só as completas (`nc`) e observadas (`obs`) entram. Nenhum preço é preenchido; uma semana sem negócio nunca vira mínimo nem saída.
- **CAGR de cada entrada nos scores e na análise de mediana:** (saída / entrada)^(365,25 / dias) − 1, com os dias reais entre as sessões.
  - As estatísticas (mediana, P25) vêm da distribuição desses CAGRs, nunca do CAGR da média.
  - O Results do Drawdown Map mostra a média e anualiza pelos anos nominais (1/3/5), o que dá cerca de 0,1 a 0,3 p.p. de diferença na mesma amostra.
- **Horizontes:** 52, 156 e 260 semanas (1, 3 e 5 anos). Uma entrada sem horizonte completo fica fora daquele horizonte.
- **MAE:** max(0, 1 − menor fechamento semanal observado no caminho / preço de entrada).
  - Uma entrada só conta no MAE com pelo menos 90% do caminho observado.
  - Os fechamentos semanais subestimam a perda intrassemanal (regra da plataforma: nada de mínimas intrassemanais).
- **Win rate:** retorno total > 0; zero não conta como acerto.
- **Excesso:** a mediana das diferenças entrada a entrada (CAGR do ativo − CAGR do benchmark nas mesmas semanas), em p.p. por ano.
  - Não é a diferença entre as medianas: no ITUB4 a 5 anos são +7,7 e +4,3 p.p.
  - No score de entrada, a vantagem compara medianas. Na tabela de Results da 1.4.0 compara médias.
- **Retornos:** nominais em moeda local, os mesmos para todo o mercado. O CAGR real (deflacionado pelo CPI mensal de `fundamentals/cpi_monthly.json`, a partir de 2005) e o CDI aparecem só como informação.
- **Períodos não sobrepostos:** os detalhes contam os períodos de manutenção que não se sobrepõem. Eles continuam compartilhando regimes de mercado e crises, então **não** são observações estatisticamente independentes.

## Score equilibrado e compras semanais (contexto do ranking)

Toda semana completa da janela é uma entrada: compra no fechamento da semana e venda no fechamento 52, 156 ou 260 semanas depois. Comprar no fechamento é uma decisão viável, porque não depende de sinal, e cobre exatamente o mesmo intervalo do benchmark.

| Grupo | Histórico | Janela comum | Score |
|---|---|---|---|
| Consolidated | 20+ anos | 20 anos | 0,4 × P3Y + 0,6 × P5Y |
| Established | 10–20 anos | 10 anos | 0,4 × P3Y + 0,6 × P5Y |
| Provisional | 5–10 anos | 5 anos | P3Y |
| Emerging | 3–5 anos | 3 anos | P1Y (informativo) |
| Insufficient | < 3 anos | — | só estatísticas |

P_H = 0,40 × S(mediana do CAGR) + 0,25 × S(P25 do CAGR) + 0,20 × S(taxa de superação do benchmark) + 0,15 × S↓(mediana do MAE).

- **Benchmarks:** Brasil, Ibovespa (índice de retorno total). EUA, SPY ajustado (retorno total do S&P 500, líquido da taxa de 0,09% a.a.).
- **Elegibilidade por horizonte:** ≥ 52 entradas válidas, ≥ 90% das entradas esperadas observadas, ≥ 90% comparáveis com o benchmark e ≥ 90% com caminho observado.
  - Sem elegibilidade não há score, e o motivo fica em `prof.code`: `data` para cobertura, `sample` para poucas entradas, `group` para menos de 10 pares, `short` para menos de 3 anos, `excluded` para os FIIs.
  - Com cobertura abaixo do mínimo, os números brutos continuam visíveis com a marca **data**, porque podem estar enviesados.
- **Detalhes técnicos:** score, mediana, P25, excesso (com a parcela que superou), win rate e MAE mediano do horizonte do grupo, mais o histórico.
  - As medianas de 1Y e 3Y, o histórico completo e o detalhamento do score ficam no diálogo.
  - O histórico completo aparece só para consulta, sem score: ativos com históricos diferentes não são comparáveis.

## Entry Performance (P90/P95 Walk-Forward)

- **Entradas:** os sinais Walk-Forward Historical do Drawdown Map (percentis expansivos, mínimo de 5 anos, sem look-ahead), com o primeiro P90 e o primeiro P95 de cada episódio.
  - O episódio começa no P90 e termina acima do P75.
  - Um P95 sempre cai dentro de um episódio P90, e os dois nunca se somam como eventos independentes.
- **Execução:** Close Below, a abertura da semana seguinte ao sinal (a mesma do Results). O sinal depende do fechamento semanal, então a entrada nunca é feita nesse fechamento.
- **Estatísticas descritivas** (`strat.z[zona].d[h]`, versão 1.1): cada horizonte (1Y, 3Y, 5Y; 5Y por padrão) usa **todas** as entradas concluídas naquele horizonte, como o Results do Drawdown Map.
  - Os campos: mediana e média do CAGR, "vs any week", excesso pareado sobre o benchmark, parcela que superou o benchmark, win rate, MAE mediano e pior MAE.
  - O n e a taxa de ganho coincidem com os do Results; `python -m profitability.diagnostics` confere isso.
- **Referência de Results (1.4.0):** a média anual de comprar em qualquer semana elegível do mesmo período Walk-Forward, com a mesma execução e o mesmo horizonte completo (`strat.ref.d[h].map.ann`). As medianas originais são preservadas para diagnóstico e scores.
- **Confiabilidade** pelo número de entradas concluídas, mostrada pelas barras da coluna Entries:
  - 10 ou mais é "eligible sample", o nível elegível dos selos Walk-Forward (de 5 a 9 os selos são provisórios, desde a 1.2.0). Ainda são poucos episódios e muitas vezes as mesmas crises, então não prova robustez.
  - 5–9 é "provisional".
  - 1–4 é "small sample".
- **Motivos sem entrada concluída** (`why[h]`):
  - `short`: menos de 5 anos, sem linhas Walk-Forward;
  - `none`: nenhum sinal;
  - `maturing`: há sinais, mas o horizonte ainda não terminou; `mat[h]` = [sinais, semana da primeira conclusão, saídas não observadas];
  - `data`: a regra de dados falhou, ou a semana de execução ou de saída não foi observada.
- **Regra de dados** (versão 1.1, análoga à do Profitability):
  - ≥ 90% das semanas do período de sinais observadas, porque uma semana sem cotação pode esconder ou deslocar um episódio;
  - ≥ 90% das entradas concluídas com ≥ 90% do caminho observado.
  - Quem falha recebe a marca **data** mesmo com números disponíveis e sai do grupo de normalização da zona.
  - Em dezembro de 2026 a regra afetava só ativos já sem score (ISAE3, GEPA4, RANI3, BMEB4).
- **Selos de entrada:** Low Historical Risk, Fast Recovery, Efficient Timing e High Historical Risk aparecem nesta visão, com a zona e o horizonte na legenda (Low/High Risk "5Y", Efficient Timing "3Y+5Y", Fast Recovery "12M").
  - Desde a 1.2.0, cada selo tem três níveis de evidência (seção Selos). O provisório leva a marca "Prov.". Em Compare, um selo elegível numa zona e provisório na outra vira um selo só ("P90/P95 · P95 Prov.").
  - Zona sem selo: a célula diz o porquê, com uma pílula:
    - "Criteria not met": avaliado e não atendido;
    - "Data quality": a avaliação foi impedida pelos dados;
    - "Insufficient evidence": menos de 5 episódios.
  - Chips: mostram os ativos elegíveis mais os só provisórios (`Fast Recovery 5 +13 prov`). A chave "Eligible only", guardada por modo de zona, faz os chips contarem e filtrarem só os elegíveis e esmaece os provisórios.
  - O alerta "Extreme loss" é um alerta de risco, não um selo: aparece como `⚠ 5Y` ao lado do Max Loss, com zona, valor e amostra no tooltip, e tem um filtro próprio.
- **Seletor de zona (1.1.1):** P90, P95 ou Compare, mais o horizonte (1Y, 3Y, 5Y).
  - O padrão é P90 e 5Y.
  - A zona, o horizonte e a ordenação de cada modo ficam salvos no navegador (`localStorage`, chave `fm-profit-entry`); os filtros não.
- **Layout anterior (1.1.1, substituído pela tabela de médias da 1.4.0):** P90 ou P95 sozinho mostrava:

  | Asset | Any Week | Median CAGR | Advantage | Win Rate | Max Loss | Entries | Classification | detalhes |
  |---|---|---|---|---|---|---|---|---|

  - **Any Week** é a referência do mesmo período Walk-Forward, com a mesma execução e o mesmo horizonte (`strat.ref.d[h]`). Não é a janela da Historical Profitability.
  - **Advantage** é a mediana das entradas menos a mediana do Any Week, uma diferença de medianas.
  - **Max Loss** é a pior perda observada a partir do preço de entrada dentro do horizonte, nos fechamentos semanais observados. Não é drawdown pico a vale. Nos critérios dos selos ela se chama MAE.
    - Sem caminho observado, aparece "not measured", nunca zero.
    - Com cobertura de caminho abaixo de 90%, aparece a marca "path X%".
    - O alerta "Extreme loss" aparece como uma marca compacta `⚠ 5Y`: é sempre uma leitura de 5 anos, qualquer que seja o horizonte exibido. O tooltip traz o valor, a zona e os episódios.
  - **Entries** mostra concluídas/sinais e barras preenchidas: 1 barra para 1–4 (small sample), 2 para 5–9 (provisional) e 3 para 10+ (eligible sample). O nível não depende só da cor, e há legenda e tooltip.
  - **Qualidade de dados:** os valores marcados ficam esmaecidos com sublinhado pontilhado e uma etiqueta "data", como na Historical Profitability.
  - **Sem entrada concluída:** uma única célula com o motivo, nunca um traço solto nem um zero.
  - **Classification:** só os selos da zona exibida, com zona e horizonte.
- **Compare:** Asset, Any Week, mediana P90, mediana P95, Classification e detalhes.
  - Cada zona mostra, numa sub-linha discreta, concluídas/sinais com as barras e o Max Loss, mais `⚠ 5Y` e "data" quando houver.
  - Nenhuma zona é destacada como vencedora.
  - O resto fica nos detalhes.
- **Ordenação:** pelos cabeçalhos, como na Historical Profitability.
  - As faixas não dependem da direção: amostras limpas de 5+ entradas, amostras limpas de 1–4, marcas de qualidade de dados, sem entrada concluída e não ranqueados.
  - Uma métrica de zona usa a amostra da própria zona e mostra uma divisória fina entre as faixas. Any Week (pela própria referência) e Asset não têm divisória.
  - Max Loss começa pela menor perda, e valores ausentes ficam sempre depois dos medidos.
- **Filtros por modo:** cada modo (P90, P95, Compare) guarda os próprios chips e mínimos, e só os do modo ativo se aplicam.
  - No P90 ou P95 sozinho, os chips de selos, ⚠ Extreme loss e ⚠ Data quality e os mínimos de More filters leem só aquela zona.
  - Filtros guardados em outro modo ou na outra visão aparecem numa nota e não se aplicam.

## Entry scores (só nos detalhes)

Os scores de zona e o Strategy combinado continuam calculados, mas saem da tabela.

- **Por que saíram:**
  - em dezembro de 2026 nenhum grupo P95 tinha 10 ativos, então o Strategy era sempre "P90 only" e repetia a coluna P90;
  - não há evidência de que esses scores antecipem resultados.
- **Conjunto dos scores (1.1.1):** os episódios com execução válida e **as duas saídas, de 3 e de 5 anos, observadas**. Os indicadores de 3 e 5 anos usam esse mesmo conjunto (`z.ns`, `z.signals`).
  - Um episódio cuja saída caiu numa semana não observada fica fora do conjunto e aparece em `z.drop`, com o horizonte da saída que faltou. O preço carregado da semana anterior nunca vira saída.
  - Os mínimos (5 episódios, 10 pares) são reavaliados depois da exclusão.
- **Cada indicador no seu horizonte (1.1.1):** a exclusão vale só para o que pareia 3Y e 5Y, que são os scores de zona e o Efficient Timing.
  - Low/High Historical Risk e o alerta "Extreme loss" usam todos os episódios com a saída de 5 anos observada (`z.d["5"]`, contagem `z.n5`).
  - As estatísticas descritivas usam cada horizonte isoladamente.
  - Uma perda extrema válida em 5Y continua visível mesmo quando o episódio sai do score.
- **Regra de caminho por horizonte (1.1.1):** ≥ 90% dos episódios do conjunto com ≥ 90% do caminho observado **em 3Y e em 5Y** (`z.dq.path`). Antes só o 5Y era conferido.
- **Referência:** any week no mesmo período elegível, com a mesma execução e as duas saídas observadas (`strat.ref.n`; `strat.ref.miss` conta as semanas excluídas). Uplift = mediana do CAGR da zona − mediana da referência.
- **Fórmulas:** Zona_H = 0,40 × S(mediana do CAGR) + 0,25 × S(uplift) + 0,20 × S(win rate) + 0,15 × S↓(mediana do MAE). Zona = 0,4 × 3Y + 0,6 × 5Y. Strategy = 0,6 × P90 + 0,4 × P95, parcial quando falta uma zona. Uma zona sem dados nunca vale zero.
- **Normalização:** mercado × zona × horizonte, entre os ativos com 5+ episódios que passam na regra de dados. O motivo de cada zona fica em `z[zona].code`: `scored`, `group`, `sample`, `maturing`, `none`, `data`, `short` ou `excluded`.

## Normalização

S = 100 × (rank − 1) / (N − 1), com empates na média dos ranks, dentro de mercado × grupo × horizonte (e zona). S↓ inverte as métricas em que menor é melhor. Com menos de 10 ativos comparáveis, não há score. As populações saem no payload (`PROF_DATA.pop`) e não mudam com filtros.

## Both Markets na 1.1.1 (rank do score, hoje só nos detalhes)

O seletor Market tem três opções: Brazil, U.S. e **Both Markets**. Em Both Markets, as duas visões mostram os ativos dos dois mercados numa tabela só, dentro do grupo de histórico selecionado. A página identifica o modo como "Cross-market ranking based on market-relative Profitability Scores".

- **Posição combinada** (`prof.xrank`, de `prof.xrank_n`): o motor ordena os Profitability Scores já calculados de um grupo de histórico, juntando os mercados.
  - A regra é a mesma dos ranks locais: ranks de competição (1, 2, 2, 4) sobre os scores **não arredondados**. Empates dividem a posição, e a ordem de cada mercado se mantém, inclusive os empates.
  - Ativos sem score não recebem posição; aparecem no fim, nunca com zero.
- **O que não muda:** nenhum score é recalculado. Cada score continua sendo uma posição percentil dentro do próprio mercado, grupo e janela.
  - Retornos em BRL e em USD nunca são normalizados juntos, e grupos de histórico diferentes nunca se misturam.
  - O rank local fica no tooltip da coluna "#" e nos detalhes.
- **Leitura:** a posição compara o lugar de cada ativo dentro do próprio mercado (Brasil contra o Ibovespa, EUA contra o SPY). Não compara retornos absolutos numa moeda comum.
  - Os retornos ficam em moeda local, e cada linha traz uma etiqueta discreta com mercado e moeda (`BR · BRL`, `US · USD`).
- **Filtros:** setor, busca e selos só escondem linhas. A posição vem do payload e não muda com eles.
- **Entry Performance em Both Markets:** os dois mercados aparecem juntos, cada ativo com os valores na própria moeda. As regras de confiabilidade, as faixas e os filtros por zona continuam os mesmos.
- **Exemplo, dados de dezembro de 2026, Consolidated:**

  | Mercado | Ativos | Com score |
  |---|---|---|
  | Brasil | 58 | 55 |
  | EUA | 78 | 78 |
  | Both | 136 | 133 |

## Selos

Os selos não somam nem tiram pontos. Sem amostra, o selo fica "not evaluated", nunca reprovado. Os limites estão em `config.json`.

**Níveis de evidência dos selos Walk-Forward (1.2.0).** Cada selo conta o próprio conjunto de episódios, no próprio horizonte:
- Low/High Risk: todo episódio com a saída de 5Y observada (`n5`);
- Fast Recovery: o menor entre as entradas com 12 meses (`n1`) e as que também têm o caminho observado (`fr.n`), as duas travas da 1.1.1;
- Efficient Timing: o conjunto dos scores, com as saídas de 3Y e 5Y observadas (`ns`).

| Nível | Episódios | Selo |
|---|---|---|
| Eligible | 10 ou mais (`min_episodes`) | as regras e os resultados da 1.1.1, sem mudança |
| Provisional | 5 a 9 (`provisional_min_episodes`) | exatamente os mesmos critérios, com a marca "Prov." |
| Insufficient evidence | menos de 5 | nenhum selo, e nunca reprovado |

- **Conflito:** um Low Risk elegível só é retido por um High Risk elegível na outra zona, como na 1.1.1. Um provisório é retido por um High Risk de qualquer nível.
- **"Data quality"** (`data: true` no `eval` da zona) marca uma avaliação que os dados impediram:
  - episódios perdidos por semanas não observadas (execução ou saída; no Fast Recovery, também caminho abaixo de 90%), sem os quais o selo chegaria a 5;
  - a regra de dados da zona falha;
  - o ativo tem dados críticos;
  - falta caminho observado com amostra suficiente.

| Selo | Visão | Regra |
|---|---|---|
| Elite (balanced) | Historical | Apenas Consolidated ou Established. Percentil do **score equilibrado** ≥90 no próprio mercado × grupo de histórico **e** mediana de (CAGR da ação − CAGR do índice nas mesmas compras de 5 anos) >0. Nem o rank de buy & hold nem o Overall concedem o selo. |
| Highly Profitable | Historical | S(mediana do CAGR) ≥ 80 e excesso mediano > 0 |
| Highly Consistent | Historical | win rate ≥ 90% **e** superação do benchmark em ≥ 60% das entradas (1.1) |
| Low Profitability | Historical | S(mediana do CAGR) ≤ 20 e excesso mediano < 0 |
| Low Historical Risk | Entry | episódios com a saída de 5Y observada (10+ elegível, 5–9 provisório); MAE mediano ≤ 15%, P90 ≤ 25%, pior ≤ 35%; retido se a outra zona tiver High Risk (regra de conflito acima) |
| High Historical Risk | Entry | episódios com a saída de 5Y observada (10+ elegível, 5–9 provisório); MAE P90 ≥ 35% ou pior ≥ 45% |
| Fast Recovery | Entry | entradas com 12 meses e caminho observado (10+ elegível, 5–9 provisório); mediana até +10% ≤ 26 semanas; ≥ 70% chegam a +10% em 12 meses (quem não chega fica no denominador) |
| Efficient Timing | Entry | episódios do conjunto dos scores, saídas de 3Y e 5Y observadas (10+ elegível, 5–9 provisório); uplift ≥ 2 p.p./ano em 3Y e 5Y; excesso mediano > 0 nos dois |

- No grupo Provisional, os selos any week usam o horizonte de 3Y e aparecem marcados "3Y". Emerging e Insufficient não recebem selos.
- Com menos de 10 episódios e pior MAE ≥ 45%, aparece o alerta "Extreme loss". A regra não mudou na 1.2.0: o alerta aparece também ao lado de um High Risk provisório, e nunca some por causa de um nível.

## Decisões tomadas antes da v1.0.0 (2026-12-28, aprovadas pelo dono)

1. **Strategy conforme a proposta.**
   - Com os dados de 2026-12-28, P90 com 5 anos completos tem 10+ episódios em só 2 ativos BR e 3 US, e 5+ em 22 BR e 15 US.
   - P95 tem 5+ em só 4 BR e 6 US, abaixo do mínimo de 10 ativos comparáveis.
   - Por isso não há score P95 nem score combinado.
2. **Janela dividida.**
   - A janela comum única de 10 anos tinha só 2 períodos de 5 anos não sobrepostos (entradas de 2016 a 2021), e nos ativos de 20+ anos a ordem da mediana 5Y nessa janela correlaciona só ρ ≈ 0,4 com a de 20 anos.
   - Por isso os ativos de 20+ anos usam uma janela de 20 anos (Consolidated) e os de 10–20 anos uma de 10 (Established).
3. **SPY ajustado** como retorno total do S&P 500 (já está no payload, validado pelo mesmo pipeline).
4. **Retornos nominais**, rotulados; o real fica como informação.
5. **FIIs fora do ranking** (BTLG11, KNRI11, HGLG11, XPML11): outra classe de ativo, e o benchmark deles (IFIX) não está disponível.

## Versão 1.1.0 (2026-12-28, aprovada pelo dono depois do diagnóstico)

- **Highly Consistent** passou a exigir também a superação do benchmark em ≥ 60% das entradas.
  - Com a regra antiga, o selo saía para 87 de 102 ativos americanos avaliáveis, porque o próprio SPY é positivo em 98,3% das janelas de 5 anos da janela de 20 anos.
  - Com a nova regra, fica em 69 (EUA) e 37 (Brasil, antes 40).
  - As 10 contradições "Highly Consistent + Low Profitability" (KO, PG, JNJ, V, ORCL, SAP, QCOM, TM, BRK-B, IGTI11) somem.
- **Regra de dados das entradas**, análoga à do Profitability (seção Entry Performance). Nenhum score mudou com os dados de dezembro de 2026.
- **Estatísticas descritivas das entradas** em 1Y, 3Y e 5Y, com todas as entradas concluídas em cada horizonte. Os scores mantêm os episódios de 5Y completos.
- **Página:** duas visões; scores de zona e Strategy só nos detalhes; motivos explícitos no lugar do "—"; marca **data** quando há números com problemas de dados; filtros de selos e de valores separados por visão (mercado, universo, setor e busca são comuns).
- **O que não mudou:** pesos, mínimos, janelas, horizontes e o cálculo dos scores. Sobre o mesmo DD_DATA, os Profitability Scores e os scores P90 da 1.1.0 são idênticos aos da 1.0.0 nos 203 ativos; só o Highly Consistent muda.

## Versão 1.1.1 (2026-12-28, aprovada pelo dono depois de uma auditoria independente)

**O defeito.** O conjunto dos scores exigia só a saída de 5 anos observada. O componente de 3 anos lia o preço da semana de saída sem conferir `obs`. Numa semana sem cotação, a grade carrega o fechamento anterior, então esse preço carregado virava saída.

O caso da auditoria foi EKTR4 P90:
- sinal em 22/10/2018 e saída de 3Y na semana de 18/10/2021, com `obs = 0`;
- 12,37 carregado de 11/10/2021;
- CAGR de 20,862% na estatística do score.

Também foram afetados ISAE3 e BAZA3, e a referência any week de 13 ativos (RIAA3 1066 → 1057, ENGI4 488 → 482, EKTR4 137 → 133, ROMI3 899 → 898…). Além disso, a regra de caminho só olhava o 5Y: EKTR4 P90 tinha 60% de MAE válido em 3Y, e ROMI3 P90 80%.

**A correção:**
- o conjunto dos scores exige execução válida e as duas saídas observadas;
- a referência segue a mesma regra;
- a regra de caminho vale em 3Y e em 5Y;
- os mínimos e as populações são recalculados;
- cada indicador mantém o seu horizonte (seção Entry scores).

**O que não mudou:** Profitability, pesos, normalização, mínimos, regras dos selos e dos alertas, estatísticas descritivas, Drawdown Map e Backtest.

**Efeito sobre o mesmo DD_DATA** (`dashboard.html` de 2026-12-28; comparação 1.1.0 × 1.1.1):

| Item | 1.1.0 → 1.1.1 |
|---|---|
| Profitability, pilares, ranks; descritivas; referência descritiva; selos any week, de risco e de recuperação | idênticos nos 203 ativos |
| Selos concedidos e alertas | nenhuma mudança |
| EKTR4 P90 | 79,4 → sem score: 4 episódios no conjunto e caminho de 3Y em 75% (`data`) |
| ROMI3 P90 | 2,2 → sem score: caminho de 3Y em 80% (`data`) |
| População do P90 no Brasil | 22 → 20; os outros 20 scores são renormalizados (BBAS3 78,6 → 79,0, rank 4 → 3; GGBR4 20,6 → 17,5; RIAA3 10,1 → 7,8) |
| EUA (P90 15, P95 6) | sem mudança |
| Outros códigos | CGRA4 P90 e EKTR4 P95 `sample` → `data`; BAZA3 P95 4 → 3; ISAE3 P90 2 → 1 e P95 1 → 0 |

`python -m profitability.diagnostics` (seção `score_set`) confere no payload bruto:
- que cada episódio do conjunto tem as duas saídas observadas;
- que 3Y e 5Y usam o mesmo conjunto;
- que os scores passam na regra de caminho nos dois horizontes;
- que a referência bate com uma contagem independente.

A seção também lista os episódios excluídos, com o preço carregado e o CAGR que a regra antiga usava. Isso reproduz os 20,862% do EKTR4.

**Página.**
- **Entry Performance:** foi reorganizada.
  - seletor de zona (P90, P95, Compare);
  - um valor por coluna e barras de confiabilidade;
  - marcas compactas `⚠ 5Y`;
  - ordenação pelos cabeçalhos com faixas;
  - filtros e ordenação por modo.
- **Revisão visual das duas visões:**
  - **Cabeçalho:** título, versão discreta, uma frase por visão e o aviso compacto de que não há capacidade preditiva demonstrada.
  - **Indicadores:** Assets e Ranked assets na Historical; ativos com entradas P90 e P95 concluídas e com sinais em maturação na Entry. Contam ativos, não episódios.
  - **Metadados numa linha:** benchmark, base de retorno e execução.
  - **Metodologia:** num diálogo aberto pelo botão "Methodology".
  - **Barra e filtros:** uma barra de controles alinhada; filtros de selos com a cor de cada selo e o estado marcado por fundo, borda e glifo.
  - **Classification:** selos empilhados.
- **Cores:** Low Historical Risk passou a verde e Low Profitability a vermelho. As marcas "data" ficam âmbar; "critical data" continua vermelho.
- **Novidade:** a opção Both Markets (seção acima).
- **Valores e cálculos:** nas duas visões, os valores, os cálculos e a ordenação por mercado não mudaram.

## Versão 1.2.0 (2026-12-28, aprovada pelo dono depois da simulação)

**Por quê.** Com o mínimo único de 10 episódios, os quatro selos Walk-Forward quase não classificavam: 21 concessões por zona em 203 ativos, e só 1 no P95 (AVGO Fast Recovery). A 1.2.0 cria os níveis da seção Selos: o elegível preserva integralmente as regras, o provisório (5–9) aplica exatamente os mesmos critérios e marca "Prov.", e abaixo de 5 não há selo.

**O que não mudou:**
- os limites financeiros, de risco, de recuperação e de qualidade de dados;
- a regra do alerta "Extreme loss";
- Profitability, Strategy, `xrank`, populações e estatísticas;
- os selos any week.

**Efeito sobre os mesmos dados** (DD_DATA, CPI e CDI iguais; comparação 1.1.1 × 1.2.0):
- **Sem mudança:** 203/203 ativos idênticos fora dos selos Walk-Forward, inclusive nos valores sem arredondamento.
- **Elegíveis:** as 21 concessões elegíveis e as avaliações das zonas elegíveis são idênticas às da 1.1.1.
- **Provisórias:** somam-se 91 concessões, 24 delas no P95:

  | Mercado | P90 | P95 |
  |---|---|---|
  | Brasil | 39 | 11 |
  | EUA | 28 | 13 |

- **Avaliações impedidas pelos dados:** 43 pares zona × selo, em 7 ativos (BMEB4, CGRA4, EKTR4, GEPA4, ISAE3, RANI3, ROMI3).
- **Provisórias em zona com marca de qualidade de dados:** 2 (EKTR4 P90 Low Risk, ROMI3 P90 High Risk). Seguem a regra de sempre: a marca de dados da zona não bloqueia selo, nem na 1.1.1.
- **Brasil Consolidated P90 (58 ativos):**

  | Situação | Ativos |
  |---|---|
  | Com selo elegível | 5 |
  | Só provisório | 18 |
  | Critérios não atendidos | 1 |
  | Qualidade de dados | 5 |
  | Evidência insuficiente | 29 |

**Sensibilidade à retirada do melhor episódio** (`python -m profitability.audit`, seção `entry_badge_sensitivity`).
- **Como foi feita:** o melhor episódio é o de maior retorno no horizonte do selo, dentro do conjunto do selo. No Efficient Timing, o melhor de 3Y e o melhor de 5Y foram retirados separadamente. O selo é reconstruído para o ativo sem aquele episódio.
- **Elegíveis (21):**
  - 7 continuam elegíveis e 13 caem para provisório;
  - 1 perde o selo pelo critério: ITUB4 P90 Efficient Timing, com 14 episódios, sem o melhor de 3Y ou sem o melhor de 5Y;
  - sem o melhor de 3Y, também perde o TSLA P90 Efficient Timing.
- **Provisórias (91):**
  - 44 continuam;
  - 42 caem abaixo de 5 (tinham exatamente 5 episódios);
  - 5 perdem pelo critério (4 Efficient Timing, 1 Fast Recovery).
- **Leave-one-out:** retirando um episódio de cada vez, 17 elegíveis e 42 provisórias sobrevivem a qualquer retirada.
- **Leitura:** quase metade das provisórias está no limite de 5 episódios. Os critérios em si costumam resistir.

## Evidências da v1.0.0 (dados de 2026-12-28; `python -m profitability.audit`)

- **Paridade:** as entradas Walk-Forward do espelho em Python são idênticas às do navegador nos 203 ativos BR/US (semana, zona, linha, preço e tipo de execução, e retornos de 1/3/5 anos).
- **Sem look-ahead:** com o histórico recortado em 2024-12-30, 2022-12-26 e 2020-12-28, todas as entradas anteriores ao corte coincidem com as do histórico completo.
- **Pesos:** mover qualquer peso de pilar em ±10 p.p., ou os pesos de horizonte para 50/50 e 30/70, mantém o ρ de Spearman ≥ 0,96 em todos os grupos.
- **Janela:** um ranking principal único de 10 anos correlacionaria ρ = 0,35 (BR) e 0,48 (US) com o Consolidated, e manteria só 3 de 9 e 5 de 10 dos selos Elite.
- **Estabilidade entre períodos:** a ordem da mediana 5Y na primeira metade da janela de 20 anos correlaciona −0,44 (BR) e 0,11 (US) com a segunda metade.
- **Strategy:**
  - Sem o melhor episódio de cada ativo, ρ = 0,94 (BR) e 0,98 (US) entre os que continuam pontuados.
  - Mas os ativos pontuados caem de 22 para 13 (BR) e de 15 para 11 (US).
  - Só com sinais a partir de 2007, nenhum ativo americano tem grupo comparável.

## Evidências do diagnóstico (dados de 2026-12-28; `python -m profitability.diagnostics`)

- **Correção:**
  - Uma reconstrução em Python puro, sem o código do motor, reproduz até a segunda casa decimal 48 valores das estatísticas any week de ITUB4, AAPL e AVGO (n, mediana, P25, win, superação, excesso, MAE, comparáveis; 3Y e 5Y).
  - Os n e as taxas de ganho das entradas batem com o Results do Drawdown Map nos ativos de caso.
- **ITUB4, 17,0% contra 10,7%:**
  - O Any week 5Y do Drawdown Map (média, período Walk-Forward desde 2000, abertura seguinte, anos nominais) dá 16,97%. O da janela de 20 anos (mediana, desde 2006, fechamento, dias reais) dá 10,71%.
  - Decomposição de Shapley:
    - janela: −4,67 p.p.;
    - média→mediana: −1,58 p.p.;
    - preço de entrada: −0,07 p.p.;
    - anualização: +0,07 p.p.
  - As entradas de 2000 a 2006 tiveram mediana de 32% a.a.
- **P95 sem score:**
  - A causa principal é a raridade: mesmo sem exigir maturação, só 10 ativos BR e 7 US têm 5 ou mais sinais P95, com média de 2,2 e 1,7 sinais por ativo.
  - A maturação de 5 anos tira poucos (10 → 4 e 7 → 6).
  - O mínimo de 10 ativos é a trava final.
- **Sem capacidade preditiva:** reconstruí o payload em 19 datas de fim de ano, de 2003 a 2021, só com as semanas conhecidas em cada uma.
  - **EUA:** correlação de Spearman média entre o Profitability Score e o retorno dos 5 anos seguintes de −0,003.
  - **Brasil:** −0,14, positiva em 4 de 19 datas. O grupo de score ≥ 70 rendeu 9,2% a.a. depois, contra 16,8% a.a. do grupo < 30.
  - **Risco:** o score também não antecipou a perda máxima futura.
  - **Limites do teste:** viés de sobrevivência, janelas de 5 anos sobrepostas e só 4 datas sem sobreposição.
  - **Score P90:** não pode ser testado, porque só existiu para 10–14 ativos (EUA desde 2016, Brasil desde 2020) e quase nenhum teve entradas posteriores concluídas.

## Limites

- **Viés de sobrevivência:** o universo é a lista monitorada hoje, sem as empresas deslistadas; os retornos absolutos têm viés para cima.
- **Entradas sobrepostas:** as entradas semanais se sobrepõem. Os períodos não sobrepostos (mostrados nos detalhes) ainda compartilham regimes e crises e não são observações independentes.
- **Poucos episódios:** os episódios P90/P95 são poucos e se repetem entre ativos (as mesmas crises).
- **MAE semanal:** subestima a perda intrassemanal.
- **SPY:** tem a taxa de 0,09% a.a.
- **Proventos do Yahoo:** os BR fora do arquivo revisado podem ter proventos incompletos (aviso por ativo).
- **Pesos e limites:** são hipóteses iniciais, não parâmetros otimizados. Mudar qualquer um exige nova versão de `config.json` e os relatórios de auditoria e diagnóstico.

## Testes, auditoria e diagnóstico

```powershell
python -m unittest profitability.test_profitability                  # respostas conhecidas + paridade no node
python -m profitability.audit dashboard.html <pasta-fora-do-repo> --cdi
python -m profitability.diagnostics dashboard.html <pasta-fora-do-repo>   # ~1 min; --skip-oos pula a validação fora da amostra
```

Uma mudança nas regras de episódio do `DRAWDOWN_SCRIPT` precisa ir também para `walkforward.py`. O teste de paridade acusa a divergência.
