# Data sources, price fixes and data quality

How each price series is built, which per-asset fixes exist and what the data-quality notes mean. The Brazilian B3 archive and the FII distributions have their own guide: [br_history/README.md](../br_history/README.md).

## Sources

| Series | Source |
|---|---|
| Weekly/monthly RSI, current price, volume, the matrix's `DD 5Y` | Yahoo Finance, except `cmc_global` assets |
| Historical drawdown, crypto | CoinMetrics; Yahoo when CoinMetrics does not expose the asset or metric to the endpoint or credentials |
| Historical drawdown, Brazilian assets in `br_history/approved.json` | The versioned B3 archive in `database/`, continued by Yahoo after a validated splice |
| Historical drawdown, FIIs in `br_history/fund_distributions.json` | Yahoo raw close adjusted by FNET notices |
| Historical drawdown, everything else | Yahoo auto-adjusted close |
| `cmc_global` market-cap indices | CoinMarketCap total market cap minus CoinMetrics BTC and ETH caps |

- A disclosed fallback is traceability information, not a data error or a publication blocker.
- A CoinMetrics drawdown series takes its weekly high, low and volume (US$) from Yahoo's weekly bars: the backtest's scale triggers and its report's volume levels.
- CoinMetrics `PriceUSD` covers completed UTC days only, so the last point of a CoinMetrics drawdown series is the table's live Yahoo price (`live_src`). The history stays CoinMetrics, and the Drawdown Map's last price and current drawdown match the table.
- Yahoo's Brazilian dividends are incomplete (largely missing before about 2010, and a few later ones missing or partial), which understates returns. The B3 ledger fixes that for approved assets. BDRs and FIIs stay on Yahoo because the ledger has no underlying-company or fund distributions.
- FIIs: Yahoo lists their distributions only from March 2022, so before that its adjusted close is the price alone. Their history is Yahoo's raw close adjusted by FNET notices, then by Yahoo's dividends after the last notice; production never calls FNET. Data Contract: source `Yahoo + FNET`, adjustment `Raw close + FNET distributions`.

## Crypto market-cap indices (`cmc_global`)

TradingView-style indices Yahoo does not carry (flag `cmc_global` in `finance_stocks.py::assets`).

- `cmc_global_history` builds them in US$ billions: CoinMarketCap's daily total market cap (the unauthenticated, undocumented endpoint behind coinmarketcap.com's charts) minus CoinMetrics' daily BTC and ETH caps. CoinMarketCap's own ETH dominance only starts in Oct/2020 and its BTC dominance reads 0 on a few days, so it is not used for history.
- CoinMarketCap's live dominance fills the in-progress day, and the whole series if CoinMetrics fails.
- Values run about 3% above TradingView's because CoinMarketCap counts every coin.
- `history_start` is 2015: before that BTC was over 85% of the market and the subtraction amplifies the gap between the two sources.
- They feed RSI, `DD 5Y`, historical drawdown and the backtest. TOTAL3 has no volume of its own.
- Data Contract: source `CoinMarketCap + CoinMetrics`, adjustment `Native close + start trim`.

## Per-asset Yahoo fixes

Flags live in `finance_stocks.py::assets`; the reason for each asset's flag is the comment next to it.

- `rebuild_adjusted`: skips Yahoo's auto-adjusted bars, which are broken for these assets, and rebuilds weekly and monthly bars from Yahoo's raw daily close plus dividends. It feeds RSI, and the drawdown unless the asset is a fund with FNET notices. On a clean series it matches Yahoo's adjusted close exactly. Data Contract: `Rebuilt adjusted close`.
- `ratio_breaks`: the Yahoo series changes price scale on a day with no adjustment. `fix_price_history` multiplies the OHLC of every bar that ends on or before the break day by its factor and divides the volume by it; a bar that straddles the break keeps Yahoo's post-break close. The fix applies to RSI, `DD 5Y`, historical drawdown and the backtest. Measure each factor against an independent price (for example the NYSE listing times USD/BRL), not only the one-day jump.
- `history_start`: drops older bars whose prices are unreliable (typically a repeated zero-volume price far from the first real trade, or a share class that barely traded).
- Data Contract: `Auto-adjusted close + ratio fix`, or `Auto-adjusted close + start trim` when only `history_start` is set.
- For an asset in `br_history/approved.json`, `history_start` and `ratio_breaks` only align the Yahoo tail; its drawdown starts at the reviewed anchor.

## Weekly grid and anchors

- The drawdown payload uses a grid of Monday-labelled weeks; the browser dates week `i` as `start + 7 days * i`.
- `drawdown_anchors.json` fixes each start and records the Yahoo series whose Monday weeks are rebuilt from daily bars. When daily reconstruction fails after retries, the generator normalizes Yahoo's weekly bars to Monday and discloses the weekly fallback.
- A hole carries the previous close on the grid, and `obs` marks the missing observation.
- A gap longer than four weeks in an anchored history triggers review (`LONG_GAP`). In a reviewed Brazilian history a gap under 13 weeks was approved with the history and the note is informational. BRL=X keeps its approved March 2006 start after an earlier long gap.
- Historical drawdown uses the entire history from the anchor, which can grow beyond 30 years. Source revisions can still change past results.
- Older Brazilian histories can contain artificial adjustment discontinuities that distort worst drawdown, CAGR and the percentiles. The initial anchor preserves the reviewed gap and adjustment-break trims, and a new potential break in an anchored history raises a Data Quality alert.
- Changing an anchor needs evidence of the break, at least 40 observed weeks in the proposed history, the before-and-after risk metrics and the owner's approval. A new asset uses the legacy start provisionally; if its registered starting quote is unavailable, use the first later observed week and flag the change in Data Quality.
- The Ibovespa (`BVSP`) starts in the week of the Plano Real (1994-07-04). Earlier quotes are nominal under hyperinflation (IPCA above 900% a year from 1990 to 1994) and would distort drawdown, CAGR, the zones and Risk. Its Yahoo closes from 1994 to 1996 were cross-checked against the Banco Central's daily Ibovespa series (SGS 7, adjusted for the index's divisions by 10).
- `index_history/` stores Yahoo's own daily and weekly Ibovespa bars from that start through `until` in its manifest (checksummed), so the start does not depend on Yahoo still serving its oldest years. The generator uses the stored bars through `until` and Yahoo's after it. Data Quality notes the stored copy (`STORED_HISTORY`) and turns it into a warning when Yahoo no longer starts at the anchor or revises a stored close by more than 0.1%. Extending `until` means rebuilding the file from the generator's own Yahoo download and updating the manifest.
- A reviewed Brazilian history starts as early as the quotes allow: the Monday after the lineage's last run of 13 or more weeks without a trade, and not before the B3 cash ledger covers the lineage (owner's rule).

## Data-quality notes (`dq`)

Each drawdown history carries notes. Critical notes distort the percentiles and the Results: they show as a red `Data quality` note in the Drawdown Map and as `Critical data` in the Data Quality tab. The values themselves are not corrected.

| Note | Meaning |
|---|---|
| `data_issue` | Set by hand in `finance_stocks.py::assets` for an unresolved problem in a Yahoo series. For an approved B3 asset the archive replaces the series; its rule records `resolved_scale_break_evidence` and the note no longer applies. |
| `FROZEN_PRICES` | Automatic: the close is unchanged for 26 or more weeks in a row (stale quotes). |
| `ILLIQUID_GAP` | Automatic and critical: 26 or more consecutive weeks without a trade. Those weeks carry the last close and still enter the percentiles and CAGR, so dropping zero-volume quotes does not by itself resolve a frozen period. |
| `DISTRIBUTION_COVERAGE` | A Brazilian history on Yahoo (FIIs, BDRs, FRAS3, assets awaiting review) against the exchange's cash ex-date marks (`ED`/`EJ` for a company; `ER`, `EA` and `ED` for a fund, not `ERS`, which marks subscription rights), from its first close to the archive's last session, within four days or the review's 45-day reach. All matched: info; up to 10% unmatched: warning; above 10%: critical (the review's `MAX_UNMATCHED`). |
| `ARCHIVE_PENDING` | Info when `br_history/approved.json` registers why the Yahoo history stays (`pending`); a warning otherwise. |
| `ARCHIVE_EARLIER_REVIEW` | On a Yahoo history: info for a fund (no notices before its start) or a registered decision (`earlier_history`); a warning otherwise. |
| Info notes | The weekly rebuild, filled weeks and the gap trim. |

## Coverage

- `finance_stocks.py::assets` is the canonical universe; derive expected coverage from it.
- The Data Contract (`Data Quality` tab) compares configured with rendered assets and shows real omissions instead of silently reducing coverage.
