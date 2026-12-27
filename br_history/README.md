# Histórico diário da B3

O pacote anual é a fonte versionável. O SQLite é reconstruído a partir do pacote e aberto em modo somente leitura pelo gerador. A importação abrange o universo dos arquivos, inclusive deslistados. O mercado fracionário é preservado na base. O Drawdown Map consulta o lote padrão e registros da BovDB cujo mercado de origem não está identificado. A ativação exige conferir a identidade e o período de cada papel.

## Reconstrução local

```sh
python -m br_history.archive package tests/br_history_review/inputs.json tests/br_history_review/v2
python -m br_history.archive build tests/br_history_review/v2/manifest.json tests/br_history_review/quotes_v2.sqlite
python -m unittest br_history.test_history
```

`package` recebe um JSON com uma lista de insumos. Cada entrada tem `id`, `path` relativo ao JSON, `kind` (`bovdb`, `cotahist` para ZIP de largura fixa, `cwi` ou `pulse`), `origin` e `publication`. Use `local_review` para uma avaliação local. O pacote registra SHA-256, cobertura, contagem de registros e autoria/origem informada. As cotações nominais e os eventos são tratados separadamente.

## Drawdown e publicação

Para gerar uma prévia, configure `FM_BR_HISTORY_DB` e `FM_BR_HISTORY_REGISTRY`. Use `FM_DASHBOARD_OUTPUT` para escrever a prévia em outro arquivo e `FM_PERSIST_HISTORY=0` para dispensar a gravação dos históricos de sinais.

O registro é um JSON com `version: 1`, `manifest_sha256` e `assets`. Cada chave em `assets` é um ticker Yahoo brasileiro. Preencha `isin`, `start`, `end`, `anchor` (segunda-feira), `sources` por ordem de preferência e `review` com a evidência da revisão da série e dos eventos. O campo opcional `events` é indexado pela data-ex. Cada entrada registra `cash` por papel anterior ao evento, `shares` em papéis novos por papel antigo e `evidence`. Use `yahoo_gaps` para intervalos de datas autorizados para preenchimento, e `resolved_scale_break_evidence` quando uma quebra de escala registrada estiver comprovadamente resolvida.

O Yahoo só entra na emenda com ao menos 20 sessões coincidentes entre os 60 pregões de referência e diferença máxima de 0,1% na escala normalizada. Uma lacuna interior requer uma emenda válida de cada lado. O último pregão confiável fica visível em Data Quality quando o complemento falha.

Quando um evento ocorre em uma lacuna, registre a cotação nominal imediatamente anterior à data-ex em `previous_close`, com `session`, `price` e `evidence`. Confira a unidade da cotação e compare as duas fontes nos pregões em torno da lacuna antes de registrar a referência.

`reviewed_yahoo_differences` aceita um mapa de data para evidência da cotação nominal confirmada. Use esse campo quando uma referência independente confirma a barra arquivada em uma sessão na qual o Yahoo diverge. Essa sessão fica fora do teste de sobreposição e o preço da base continua no gráfico.

O workflow lê `br_history/approved.json` e `database/manifest.json`. Fontes publicáveis declaram `publication: "approved"` e `publication_evidence` no pacote. O registro também contém `publication_evidence`, incluindo a autorização do conteúdo derivado exibido pela página. A âncora pública de cada ativo precisa coincidir com a aprovada no projeto. Para voltar a uma versão anterior, restaure juntos o pacote e seu registro, com as âncoras correspondentes.

`method: "calibrated"` usa OHLC arquivado em trechos com pelo menos 20 pregões de referência sobrepostos que confirmam uma escala estável. A série diária do Yahoo cobre os demais pregões. Para instrumentos novos com um único ISIN, o gerador tenta a mesma verificação nas fontes de `discovery_sources`. As séries em `yahoo_daily` usam o Yahoo diário sob a âncora registrada após a comparação de risco. O objeto `pending` explica o motivo da revisão por ticker.

O SQLite de avaliação, os insumos e as prévias ficam em `tests/br_history_review/`. Essa pasta está no `.gitignore`. Dados sem autorização de redistribuição ficam fora do Git público e do GitHub Pages.

## Auditoria

```sh
python -m br_history.review tests/br_history_review/quotes_v2.sqlite tests/br_history_review/v2/manifest.json tests/b3_pipeline_comparison/dashboard_yahoo.html tests/br_history_review/yahoo tests/br_history_review/full_audit --as-of 2026-12-27
python -m br_history.audit tests/br_history_review/quotes_v2.sqlite tests/br_history_review/v2/manifest.json tests/b3_pipeline_comparison/dashboard_yahoo.html tests/br_history_review/dashboard_public.html tests/br_history_review/yahoo tests/br_history_review/full_audit --as-of 2026-12-27
```

Passe os dois HTMLs gerados e uma pasta que contenha os CSVs diários do Yahoo por ticker Yahoo, por exemplo `WEGE3.SA.csv.gz`. A auditoria usa o JavaScript do dashboard em Node.js e gera inventário, cobertura por ativo, diferenças de métricas, contagens de entradas e resultados de 1, 3 e 5 anos nas janelas disponíveis.
