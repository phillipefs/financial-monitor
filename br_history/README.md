# Histórico diário da B3

O Drawdown Map dos ativos brasileiros usa uma base própria, versionada em `database/`, sem depender de outro projeto em tempo de execução. O CI reconstrói o SQLite a partir do pacote e nunca consulta a B3, a BovDB ou outro terceiro.

## Fontes

| Período | Cotações | Observação |
|---|---|---|
| 1995-01-02 a 2020-12-30 | BovDB V2 (CC BY-NC 4.0) + COTAHIST fora do BDI 02 | A BovDB guarda só o BDI 02 (lote padrão) e é idêntica ao COTAHIST oficial nele: 0 divergências em 1,84 milhão de pregões de 1995 a 2020. Os pregões que a B3 classificou em outro BDI do mercado à vista vêm do COTAHIST (`supplement`, dez/2026): META (61) em 1997–2001 (POMO4, RAPT4, RIAA3, CGRA4), recuperação judicial (08), units no 14 em 2006–2007 (EQTL11, TRNA11), FIIs (12) e outros. |
| 2021-01-04 em diante | COTAHIST anual da B3, baixado manualmente | A BovDB a partir de fev/2021 tem tickers com a série de outro papel (ex.: CXSE3 = CMIN3) e fica fora. |
| Depois do último COTAHIST | Yahoo Finance | Entra só após a emenda validada (ver abaixo). |

O pacote guarda o lote padrão (TPMERC 010) de todos os instrumentos (ações, units, FIIs, ETFs e BDRs), com preços por ação (divididos pelo FATCOT), ISIN, `ESPECI` e `DISMES`. Um ativo novo encontra histórico sem novo download.

Proventos e eventos vêm da B3 (`GetListedCashDividends` e `GetListedSupplementCompany`, os mesmos endpoints usados pelo projeto b3-pipeline-data-and-backtest-framework), com três correções: a data-ex é o pregão seguinte à data-com (`lastDatePriorEx`), não há teto de fator, e os valores e preços de referência são divididos por `quotedPerShares`. Os dividendos recentes que o histórico paginado ainda não mostra vêm do resumo de 12 meses do complemento. Restituição de capital em dinheiro (`REST CAP DIN`) conta como provento. A B3 lista cada parcela de um provento como uma linha idêntica (mesma data-com e mesmo valor, sem a data de pagamento); o livro soma as parcelas e registra a quantidade na fonte (`(2 installments)`). Exemplo: o JCP de dez/2023 da Cemig, R$ 0,601 por ação, aparece como duas linhas de R$ 0,3005. No complemento, cada parcela traz a data de pagamento. Até dez/2026 o livro guardava uma única parcela, o que subestimava os proventos de 25 ativos (CMIG4 e CLSC4 em cerca de 4,5 pontos por ano no CAGR de 10 anos).

## Montar o pacote

A versão nova nasce do pacote atual mais o COTAHIST anual (`COTAHIST_A{ano}.TXT` ou `.ZIP`, baixado manualmente do site da B3) do último ano do pacote em diante:

```sh
python -m br_history.archive extend database/manifest.json W/pkg COTAHIST_A2026.TXT [COTAHIST_A2027.TXT ...]
python -m br_history.events fetch W/b3_events --issuers-from database/manifest.json
python -m br_history.events normalize W/b3_events W/pkg/manifest.json
python -m br_history.archive build W/pkg/manifest.json W/pkg.sqlite --public
```

`extend` copia sem mudança os anos anteriores. O último ano do pacote só pode ser trocado pelo arquivo anual completo, e cada cotação que o pacote já tinha precisa voltar idêntica; senão o comando falha. As datas-ex do período novo saem da mudança de `DISMES` no COTAHIST, a partir do ano anterior do pacote. Anos mais antigos ficam congelados. Atualização anual: em janeiro, baixe o arquivo completo do ano que terminou, rode `extend`, baixe de novo o livro de eventos e rode a revisão. Como o `end` de todas as regras muda, a promoção usa `--replace-existing`, depois da aprovação do dono.

Os arquivos anuais saem do link direto da B3, `https://bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_A{ano}.ZIP` (de 5 a 100 MB cada). Baixe-os em `files/`, que fica fora do Git, e apague-os depois da promoção: o pacote já guarda o que eles trazem.

Os anos da BovDB foram completados com `python -m br_history.archive supplement database/manifest.json W/pkg files/COTAHIST_A1995.ZIP ... files/COTAHIST_A2020.ZIP`. Para cada ano, ele confere que o BDI 02 oficial bate com a base por ISIN e dia e acrescenta as demais cotações do mercado à vista com o ticker da base para o ISIN (em 1997 a B3 escreve "POM 4" onde a BovDB escreve POMO4). Pula o pregão que o papel já tem e os casos com duas cotações do mesmo papel no dia. As datas-ex desses pregões saem do `DISMES` oficial, e as linhas existentes ficam byte a byte iguais. Os COTAHIST de 1995–2020 foram apagados depois da promoção; o manifesto (`supplement.inputs`) guarda o SHA-256 de cada um.

A versão v2 (dez/2026) foi montada do zero com `package` e a receita `br_history/package_inputs.json`: BovDB V2 até 2020 (`tests/Database_define.db`), COTAHIST 2021–2026 e o COTAHIST 2020 como verificação. Esses arquivos foram apagados depois que o `extend` reproduziu o pacote byte a byte; o manifesto guarda o nome e o SHA-256 de cada um. Para remontar do zero, baixe de novo a BovDB (DOI 10.7910/DVN/TMB4IG) e os COTAHIST da B3. `package` falha se o COTAHIST de verificação divergir em qualquer pregão comum da BovDB. A BovDB grava a data-com (a data-ex é o pregão seguinte).

## Revisão por ativo

```sh
python -m br_history.review tests/br_history_review/v3.sqlite tests/br_history_review/v3pkg/manifest.json \
    tests/br_history_review/dashboard_head.html tests/br_history_review/yahoo_raw tests/br_history_review/review \
    --as-of 2026-12-27
```

A pasta Yahoo contém um CSV por ticker com `Close`, `Adj Close`, `Dividends` e `Stock Splits` (download diário com `auto_adjust=False` e `actions=True`). Para cada ativo, a revisão:

1. **Linhagem.** Une as trocas de ticker de `br_history/lineage.json` (ex.: ITAU4 → ITUB4, DROG3 → RADL3, AMBV3 → ABEV3 com conversão de 5 ações) e as conversões de classe (ex.: LEVE4 → LEVE3 e UGPA4 → UGPA3 na migração para o Novo Mercado, CLSC6 → CLSC4). Cada troca tem a evidência dos preços na data e, quando o Yahoo emendou a mesma série, a estabilidade da razão. O livro de proventos de cada trecho vem da raiz do próprio ticker ou de qualquer sucessora, porque a B3 pode guardar o histórico na raiz intermediária (TCSL3 sob TIMP).
2. **Eventos de ações.** Confronta desdobramentos, grupamentos e bonificações da B3 e do Yahoo com o preço nominal e com as marcas de data-ex da bolsa (`EB`/`EG`/`DISMES`). Fontes que dão datas diferentes para o mesmo evento, sem pregão entre elas, viram um único evento. Vale a proporção da fonte: a da B3 quando ela e o Yahoo concordam (uma linha repetida para cada classe da linhagem conta uma vez); senão, a fonte que melhor explica a mediana dos cinco fechamentos depois da data-ex contra os cinco antes. Uma fonte só é descartada quando essa semana a contradiz em mais de 50% (o Yahoo dá x0,05 para o grupamento de 100 para 1 da ABEV3 em 2007). Um evento que nenhuma fonte lista, ou que nenhuma fonte explica, é inferido quando a marca da bolsa coincide com um salto para uma razão simples. Até dez/2026 a revisão escolhia a opção mais próxima do primeiro negócio da data-ex, e o movimento do mercado no dia, um dividendo na mesma data ou um negócio isolado trocavam a proporção listada por uma redonda em 37 eventos de 20 ativos (VULC3 2016: grupamento de 4 para 1 lido como 5 para 1 por causa de um negócio de 300 ações; CMIG4, BBDC4, ITUB4, SHUL4). Os avisos oficiais (SEC 6-K, CVM, RI) e a contagem de ações do Formulário de Referência confirmaram as proporções das fontes. Os eventos aceitos ficam em `share_events`, cada um com a evidência; os rejeitados vão para o relatório. `br_history/reviewed_events.json` guarda, com evidência, os eventos que as fontes erram (desdobramento 3:1 da BBDC4 em 2004, bonificação de 100% da GOAU3 junto com o grupamento de 2003, devolução de capital em ações da Vale pela BRAP4 em 2021, a bonificação de 30% da Gerdau junto com o grupamento de 2003 na GGBR4, que cada fonte lista pela metade, a bonificação de 50% da Cemig em 2007 e o desdobramento seguido de resgate da Elektro em 2001, que não mudou a quantidade de ações) e substitui o que a revisão infere. A inferência pelo gap de abertura pode errar quando o mercado se move no mesmo dia: na ITSA4 ela deu 5% em 2009 e 2018 e 1 para 9 em 2015, onde a Itaúsa bonificou 10%. Por isso, um emissor que publica o histórico completo merece a conferência evento a evento.
3. **Proventos.** Aplica o livro da B3 na data-ex e confere cada marca de dinheiro da bolsa (`ED`/`EJ`). Uma marca casa com o livro quando há provento até 4 dias dela, ou até 45 dias quando o papel não negociou entre as duas datas (a B3 às vezes registra outra data-com; o ajuste cai no mesmo pregão). A âncora começa depois das marcas sem valor que antecedem a cobertura do livro. Subscrições com preço abaixo do fechamento entram pelo fator de direitos, `(P + r·S) / ((1 + r)·P)`. Quando a subscrição cai no mesmo dia de uma bonificação `b`, a proporção vale sobre a posição já bonificada: `(P + b·r·S) / (b·(1 + r)·P)`. Proventos e subscrições que o livro não tem entram por `reviewed_events.json` (`events` e `rights`), com a fonte do emissor: a planilha "Full History" do RI da Itaúsa traz as 14 bonificações, as 21 subscrições e os proventos de 1995, que a B3 não registra. Esses proventos revisados também contam para a cobertura que define a âncora. Antes de 2009, o formulário IAN da CVM (grupo 6, "Proventos em Dinheiro") lista cada provento dos três anos anteriores; ele trouxe os da WEG de 1995 a 2004 (os JCP de 1998 a 2004 aparecem líquidos de IR: bruto = líquido ÷ 0,85) e a devolução de capital em ações da Perdigão de 2006, que nem a B3 nem o Yahoo listam. Da mesma forma, os IAN da IKPC (KLAB4, incorporada pela Klabin S.A. em dez/2001 à razão de 1 para 1) trouxeram os dividendos de 1995 a 2001 e a bonificação de 25% de 1995 da KLBN4. O visualizador antigo da CVM (siteempresas.bovespa.com.br/dxw) serve os IAN, DFP e ITR de 1997 a 2009; ele precisa de sessão. A FRAS3 fica no Yahoo: o livro da B3 não tem os proventos da Fras-le de 2003 a 2025 com nenhum nome de pregão, e a empresa não publica um histórico consolidado. O Yahoo traz os 33 proventos de 2014 em diante, todos batendo com as marcas da bolsa. Quando a B3 dá o direito de uma unit em ações por unit ao preço por ação (SANB11 em 2013), a revisão o converte para a unit antes de comparar o preço. Cisões e devoluções de capital em ações usam o valor do Yahoo quando existe; senão, o gap de abertura da data-ex, com aviso para revisão.
4. **Liquidez.** A âncora proposta é a segunda-feira seguinte à última sequência de 13 semanas ou mais sem negócio (regra aprovada pelo dono em 27/12/2026). Lacunas menores só repetem o último fechamento por algumas semanas; a revisão avisa quando alguma janela de 52 semanas depois da âncora tem menos da metade das semanas negociadas. Um problema sem solução no primeiro ano, ou antes do início publicado, leva a âncora para depois dele.
5. **Checagens.** Saltos nominais e mudanças de base do Yahoo perto de uma marca de evento de ações bloqueiam o ativo; num papel ilíquido vale a marca em qualquer dia entre os dois negócios. Um salto acima de 3× que nenhum evento explica também bloqueia (evento faltando ou negócio isolado fora de preço) e, no primeiro ano, leva a âncora para depois dele. Os demais saltos são movimentos de mercado ou inconsistências do Yahoo e ficam só no relatório. A emenda com o Yahoo compara preços negociados (o fechamento nominal da base contra o fechamento do Yahoo sem proventos e sem desdobramentos posteriores): exige ao menos 20 pregões comuns entre os 60 últimos e 3 dos 5 mais recentes dentro de 0,1%. A base é reescalada pelo fator de ajuste do Yahoo no último pregão comum, que só contém os proventos e desdobramentos posteriores; um provento que só uma das fontes conhece antes da emenda (comum nos últimos dias do ano) não bloqueia a série. Na manhã da data-ex, antes do primeiro negócio, o Yahoo traz o provento numa linha sem preço e já ajustou os fechamentos anteriores; ele conta contra o último fechamento antes dele (até dez/2026 essa linha era descartada e a emenda falhava nesse dia: BBDC4, RENT3 e MULT3 em 29/12/2026). Sem as colunas de proventos do Yahoo, a emenda volta a comparar fechamentos ajustados.

Saídas: `review.csv` (status, motivos, métricas antes e depois), `rules.json`, `payload.json` e `registry_preview.json`. Os status são `candidate`, `decision` (encurta o histórico publicado ou começa antes de um `history_start` registrado) e `pending` (fica no Yahoo: FIIs e BDRs, cujos proventos a B3 não traz, e ativos com problema aberto).

## Registro e publicação

`br_history/approved.json` (versão 2) contém só os ativos aprovados, e `owner_decisions` registra as decisões do dono sobre inícios que mudam um `history_start` ou encurtam o histórico publicado. Cada entrada tem `start`, `end`, `anchor` (segunda-feira), `lineage`, `b3_events` (emissor, classe e período do livro de proventos), `share_events`, `events` (valores revisados de uma data-ex, que substituem o dinheiro da data e preservam o evento de ações), `drop_events` e `review`. Sem ativos aprovados, o gerador mantém todos os brasileiros no Yahoo.

`python generate_dashboard.py` usa o pacote de `database/`, construído em `.cache/br_history/` e reaproveitado enquanto o SHA-256 do manifesto não mudar. Para testar outro pacote, informe juntos `FM_BR_HISTORY_DB` e `FM_BR_HISTORY_REGISTRY`, e use `FM_DASHBOARD_OUTPUT` para gravar a prévia em outro arquivo. Em produção, a âncora de cada ativo aprovado precisa coincidir com `drawdown_anchors.json`. Para voltar a uma versão anterior, restaure juntos o pacote, o registro e as âncoras.

## Fundos imobiliários (FNET)

O livro de proventos da B3 não tem os rendimentos dos fundos, e o Yahoo só os lista a partir de março de 2022 (mais dois avulsos em 2017): antes disso, o ajustado do Yahoo de um FII é só o preço (CAGR do HGLG11 de 5,2% em vez de cerca de 10%). Os FIIs ficam com os preços do Yahoo e os rendimentos do FNET, o sistema de documentos de fundos da B3: cada fundo publica um aviso estruturado de "Rendimentos e Amortizações" com o valor por cota e a data-base (último dia com direito). `br_history/fund_distributions.json` guarda, por fundo, o CNPJ, a linhagem de ISINs (o BTLG11 era o TRXL11 até novembro de 2019, o mesmo fundo com outro gestor) e os rendimentos, um por linha.

```
python -m br_history.funds fetch [TICKER ...]   # baixa os avisos (cache em .cache/fnet) e regrava o arquivo
python -m br_history.funds check [TICKER ...]   # confere com as marcas da bolsa, a lista da B3 e o Yahoo
```

- O parser lê os dois esquemas do FNET (um ISIN por aviso até 2022; depois um bloco `Provento` por ISIN, que inclui recibos de subscrição como o HGLG13) e guarda só o ISIN da cota. Dois rendimentos na mesma data-base com períodos diferentes somam (KNRI11 em 28/12/2017: dezembro e a antecipação de janeiro); o mesmo período com valores diferentes é recusado.
- A série é o fechamento bruto do Yahoo (só pregões com negócio, sem os ticks fora de 0,5x–2x da mediana de 20 dias) multiplicado, em cada data-base e antes dela, por 1 − valor / fechamento nominal da bolsa na data-base. Depois do último aviso, os dividendos do Yahoo assumem; a produção nunca consulta o FNET.
- O preço negociado exibido é o fechamento nominal da bolsa onde o arquivo tem o papel, e o bruto do Yahoo depois dele. O mesmo vale para FRAS3 e JBSS32.
- O Yahoo embute no bruto o fator de direitos de algumas emissões (só de 2022 ao início de 2024, até 1,3%); a série mantém isso e não aplica outros direitos.
- Conferência de dez/2026: todas as marcas de rendimento da bolsa (`ER`, `ERA`, `EA`...; `ERS` marca a subscrição e só coincide com um rendimento por acaso) têm aviso; a lista da B3 dos últimos 12 meses bate 12 de 12 em cada fundo; os 58–59 dividendos do Yahoo batem em yield dentro de 1% (os do Yahoo antes de cada emissão vêm multiplicados pelo fator de direitos).
- O histórico começa na semana depois da qual toda marca de dinheiro do primeiro ano tem aviso (aprovado pelo dono em dez/2026): BTLG11 em 16/01/2017, KNRI11 em 06/02/2017 (falta o aviso de janeiro de 2017), HGLG11 em 03/04/2017; o XPML11 mantém o início de 2020. O `check` sugere esse início para um fundo novo.
- `DISTRIBUTION_COVERAGE` repete a conferência das marcas a cada geração para todo histórico brasileiro no Yahoo.

## Adicionar um ativo

A skill `add-asset` (`.agents/skills/add-asset/SKILL.md`) traz o roteiro completo. Os comandos de apoio ficam em `br_history/workflow.py`:

```sh
python -m br_history.events fetch W/b3_events PINE --issuers-from database/manifest.json   # cache novo: todos os emissores + o novo
python -m br_history.workflow diff-ledger database/events.csv.gz W/pkg/events.csv.gz --until 2026-12-23
python -m br_history.workflow yahoo W/yahoo_raw                                         # dados diários que a revisão lê
python -m br_history.workflow promote W/pkg W/review/registry_preview.json PINE4.SA
python -m br_history.workflow fundamentals-seal                                         # registra o overrides.json novo
python -m br_history.workflow fundamentals-check PINE4.SA                               # modelo, integridade, CNPJ, Banco Central
```

`normalize` recusa um cache sem algum emissor do livro atual, porque o livro é refeito só a partir do cache. `diff-ledger` ignora a data da consulta e mostra o que muda por emissor. `promote` confere os checksums do pacote, exige que a revisão tenha rodado sobre ele e recusa uma revisão que mude um ativo já aprovado (só passa com `--replace-existing`, depois da aprovação do dono). `--keep TICKER` mantém a regra aprovada de um ativo que a revisão propõe mudar, quando o dono recusa a mudança; registre o motivo em `owner_decisions` (ex.: EQPA3 em dez/2026). Depois copia o pacote para `database/` e registra a regra e a âncora; um início marcado como `decision` exige `--decision` com a decisão do dono.

Para os Fundamentals, banco, seguradora, holding ou fundo precisam de uma entrada em `fundamentals/overrides.json`, definida pelo modelo de negócio. A atualização mensal para se algum arquivo do runtime congelado diferir de `fundamentals/freeze/runtime_candidate.json`. Por isso `fundamentals-seal` registra o novo hash do `overrides.json`, e recusa se qualquer outro arquivo congelado tiver mudado. `fundamentals-check` confirma que a atualização mensal vai achar a empresa: o CNPJ pelo cadastro de valores mobiliários da CVM e, para um banco, o conglomerado no IF.data do Banco Central.

## Auditoria

```sh
python -m br_history.audit tests/br_history_review/dashboard_head.html tests/br_history_review/dashboard_preview.html tests/br_history_review/audit
python -m unittest br_history.test_history
```

A auditoria compara dois dashboards gerados e roda o JavaScript do Drawdown Map em Node.js. Para cada janela, método (Walk-Forward e In-Sample) e execução (Close Below e Line Price), ela confere drawdown, CAGR e ordem dos percentis, entradas só em semanas observadas e fechadas, execução na abertura seguinte, horizontes de 1, 3 e 5 anos e a igualdade entre os pontos do gráfico e o Results.
