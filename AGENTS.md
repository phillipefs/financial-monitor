# Financial Monitor Agent Guide

## Project Rules

- Treat `generate_dashboard.py` as the official dashboard generator and `dashboard.html` as generated output.
- `dashboard_prototico.html`, when present, is an untracked design reference. The generator never reads it; port approved changes into `generate_dashboard.py` instead.
- Do not edit `dashboard.html` directly unless the user explicitly asks for a prototype or generated HTML patch.
- Keep unrelated user changes intact. Check `git status --short` before and after edits.
- Prefer narrow, verifiable changes. Run the smallest useful validation for the files touched.

## Shared Skills

- `.agents/skills/` is the canonical source for project skills.
- `.codex/skills/` and `.claude/skills/` are generated copies for each tool.
- Edit skills only in `.agents/skills/`.
- After changing a skill, run `powershell -ExecutionPolicy Bypass -File scripts/sync-skills.ps1`.
- Use `powershell -ExecutionPolicy Bypass -File scripts/sync-skills.ps1 -DryRun` to inspect the sync without writing.
- Validate changed skills with `python C:\Users\phill\.codex\skills\.system\skill-creator\scripts\quick_validate.py <skill-folder>` when available.

## Dashboard Work

- After Python changes, run `python -m py_compile generate_dashboard.py`.
- After generator changes, run `python generate_dashboard.py` when data access is available.
- The generator may update `dashboard.html` and snapshot history as part of normal operation.

## Production Execution

- Production cadence comes from the GitHub Actions `schedule` block in `.github/workflows/update-dashboard.yml`. The cron lines in that file are the source of truth; as of Dec 2026 it runs once a day at 11:07 UTC (08:07 BRT) on weekdays and on weekends, and the other weekday cron lines are commented out.
- The `schedule` block is enabled on purpose. Do not recommend disabling it or moving cadence to an external trigger unless the user explicitly wants to change scheduling ownership.
- `workflow_dispatch` stays enabled for manual runs.
- GitHub can start scheduled runs hours after the cron time. A late `schedule` run is expected behavior, not a defect.
- Pushes to `main` or `master` also run the workflow and deploy the generated dashboard to GitHub Pages.

## Data Sources and Fallbacks

- Weekly/monthly RSI, current price, volume, and the table's `DD 5Y` use Yahoo Finance data, except for `cmc_global` assets (below).
- Historical crypto drawdown uses CoinMetrics as the primary source. Yahoo Finance is an accepted fallback when CoinMetrics does not expose the required asset/metric to the current endpoint or credentials.
- CoinMetrics PriceUSD only covers completed UTC days, so the latest point of a CoinMetrics crypto drawdown series is the table's live Yahoo price (`live_src`). The history stays CoinMetrics; this keeps the drawdown modal's last price and current drawdown in step with the table.
- Assets flagged `cmc_global` in `finance_stocks.py::assets` (TOTAL2 and TOTAL3 as of Dec 2026) are TradingView-style crypto market-cap indices that Yahoo does not carry. `cmc_global_history` builds them in US$ billions from CoinMarketCap's daily total market cap, using the unauthenticated, undocumented endpoint behind coinmarketcap.com's charts, minus CoinMetrics' daily BTC and ETH caps. CoinMarketCap's own ETH dominance only starts in Oct/2020 and its BTC dominance is 0 on a few days. CoinMarketCap's live dominance fills the in-progress day, and the whole series if CoinMetrics fails. The values run about 3% above TradingView's because CoinMarketCap counts every coin. Both start at 2015 through `history_start`: before that BTC was over 85% of the market, so the subtraction amplifies the gap between the two sources. They feed RSI, `DD 5Y`, historical drawdown and the backtest. TOTAL3 has no volume of its own. The Data Contract shows the source as `CoinMarketCap + CoinMetrics` and the adjustment as `Native close + start trim`.
- A disclosed fallback is traceability information, not automatically a data error or publication blocker.
- Historical drawdown for non-crypto assets uses Yahoo Finance auto-adjusted close data.
- The drawdown payload uses a grid of Monday-labelled weeks. The browser dates week i as `start + 7 days * i`. The manifest `drawdown_anchors.json` fixes the start and records the Yahoo series that need Monday weeks rebuilt from daily bars. A hole carries the previous close on the chart grid, with `obs` marking the missing observation. A gap longer than four weeks in an anchored history triggers review. BRL=X retains the March 2006 start approved after the earlier long gap.
- Each drawdown history carries data-quality notes (`dq`). Critical notes distort the percentiles and the Results: they show as a red `Data quality` note in the Drawdown Map and as `Critical data` in Data Quality. The values themselves are not corrected.
  - `data_issue` in `finance_stocks.py::assets` flags unresolved problems investigated by hand, including GOAU3. BBDC4 and B3SA3 use `history_start` after their COTAHIST-verified scale breaks.
  - `FROZEN_PRICES` is automatic: a close unchanged for 26 weeks or more in a row (stale quotes), as in SUZB3, LEVE3 and CEEB3.
  - Info notes record the weekly rebuild, filled weeks and the gap trim.
- Assets flagged `rebuild_adjusted` in `finance_stocks.py::assets` (XPML11 as of Dec 2026) skip Yahoo's auto-adjusted bars, which are broken for them, and use Yahoo raw daily close plus dividends rebuilt into weekly and monthly bars, for both RSI and drawdown. On clean series this matches Yahoo's adjusted close exactly. The Data Contract shows it as `Rebuilt adjusted close`.
- Assets with `ratio_breaks` in `finance_stocks.py::assets` (JBSS32 and UGPA3 as of Dec 2026) have Yahoo series that change price scale on a day with no adjustment. `fix_price_history` multiplies the OHLC of every bar that ends on or before each break day by its factor and divides the volume by it. A bar that straddles the break keeps Yahoo's post-break close. The fix applies to RSI, `DD 5Y`, historical drawdown and the backtest. `history_start` drops older bars whose prices are unreliable (UGPA3 before Sep/2011; CGRA4 and RIAA3 before 17 Jan 2000, where Yahoo repeats a zero-volume price 7-10x the first real trade; VULC3 before 15 Jun 2007, where Yahoo's prices are broken; FRAS3 before 8 Jan 2014, when the ON class barely traded; KEPL3 before 2008, which spans years of a repeated zero-volume price and the 2007 recapitalization; EQPA3 before 23 Apr 2013, where zero-volume prices up to 2x the first real trade survive the automatic break trim). Each factor is measured against an independent price, such as the NYSE listing times USD/BRL, not only the one-day jump. The Data Contract shows it as `Auto-adjusted close + ratio fix`, or `Auto-adjusted close + start trim` for an asset with only `history_start`.

## Historical Data Quality

- Older Brazilian equity histories can contain artificial adjustment discontinuities that would distort worst drawdown, CAGR, and drawdown percentiles.
- The initial anchor preserves reviewed gap and adjustment-break trims. A new potential break in an anchored history generates a Data Quality alert. Update an anchor only with evidence of the break, at least 40 observed weeks in the proposed history and approval of the before-and-after risk metrics. A new asset uses the legacy start provisionally. If the registered starting quote is unavailable, use the first later observed week and flag the change in Data Quality. When daily reconstruction fails after retries, normalize the available Yahoo weekly bars to Monday and disclose the weekly fallback.

## Coverage and History Persistence

- `finance_stocks.py::assets` is the canonical asset universe. Derive expected coverage from it; do not hardcode totals such as 121 or 122.
- The Data Contract must compare configured versus rendered assets and expose real omissions instead of silently reducing coverage.
- Local runs do not persist snapshot history unless `FM_PERSIST_HISTORY=1` is set.
- Production sets `FM_PERSIST_HISTORY=1`; the workflow commits `snapshot_history.json` and `signal_history.json` so signal changes and KPI deltas survive between runs.

## Financial Semantics and Intended Behavior

- Weekly and monthly RSI signals intentionally use the latest available market data, including the current in-progress period.
- Signals are intended to reflect the current market condition and may change before the weekly or monthly period closes. This is expected behavior, not a reliability defect.
- Do not classify current-period RSI as "unconfirmed" or "provisional", and do not expose an `OPEN_WEEKLY_BAR` data-quality warning.
- Do not recommend waiting for a closed weekly bar unless the user explicitly requests a strategy change.
- Volume confirmation intentionally uses the last closed weekly bar and compares it with the previous four completed weeks.
- The table's `DD 5Y` intentionally measures drawdown from the most recent peak inside the five-year window.
- The drawdown modal intentionally shows both five-year current drawdown and historical current drawdown. These values are not expected to match.
- The drawdown modal (Drawdown Map) has window buttons `Historical`, `20Y`, `15Y`, `10Y` and `5Y`, then `Results`. A window recomputes the chart and KPIs in the browser from `DD_DATA` prices. Inside a window, the drawdown restarts from the window's own running high, as `DD 5Y` does, and worst drawdown, underwater share and CAGR cover only those years. Windows longer than the asset's history are disabled (14 days of tolerance). The window, the view, `Lines`, `Entry` and `Line history` persist while the page is open. The drawdown chart labels the trough of each past episode below P95 with a green price only, with no dot and no prefix, to save space. An episode runs from reaching P95 until the drawdown climbs back above P75. When P90 is less than 5 points above P95, reaching P90 also starts an episode. The price is the current high times the same drawdown, as in the tooltip's "Same DD today". The ongoing episode is not labelled. The matrix's `Zone` column, the `DD Zone` filter, Setup Buy and Priority still use the generator's full-history percentiles (`st`), whatever the modal shows. Do not switch them to a window or to Walk-Forward without a point-in-time backtest of the user's entry system (see the zone entry study).
- `Lines` picks the P75/P90/P95 lines of the chart, the dots and the Results: `Walk-Forward` or `In-Sample`. The chart opens with In-Sample and the Results with Walk-Forward; each view keeps its own choice.
  - Walk-Forward rebuilds, week by week, what the selected view showed at the time, from earlier weeks only. `Historical` uses expanding lines: percentiles of every earlier weekly drawdown from the all-time high, after 5 years of history (numpy linear quantile and Python rounding; P50 with JS rounding).
  - An N-year window uses Rolling N: each week's lines are the percentiles of the N-year view as it looked at the previous week's close, with the drawdown restarted at that window's running high, and the week's own drawdown is measured from the same window's high. Rolling signals need N full years before the week, with no tolerance.
  - Episodes run over the whole series and the window only filters the entries shown, so no episode restarts at the window's start. New weeks never change past lines or entries.
  - In-Sample uses fixed percentiles of the selected window, including later weeks (look-ahead). With `Historical` and `Line Price` it reproduces the Results as they were before Walk-Forward (Dec 2026).
  - `Line history` (Walk-Forward chart only, off by default) draws each week's P75/P90/P95 as steps, and the tooltip then shows that week's lines.
  - The P95 chip, the legend and the dashed lines show today's lines of the chosen methodology, from complete weeks, tagged `expanding`, `rolling NY`, `full history` or `NY window`. The high chip shows the high the drawdown is measured from.
- The Drawdown Map's `Results` button, after `5Y`, swaps the drawdown chart for an entry study at the same height. It has three rows, P75, P90 and P95, and an `Any week` benchmark row.
  - P90/P95 episodes start when the weekly close drawdown reaches P90 and end when it climbs back above P75; their entries are the first week at or below P90 and the first week at or below P95, which can be the same week. P75 runs its own episodes, from the first week at or below P75 until the drawdown climbs back above its median (P50). With Walk-Forward each week uses its own lines.
  - Entries are detected on the weekly close, never on intraweek lows. Lows were tested in Dec 2026 and rejected: shallow wicks, quick re-entries and bad Yahoo prints inflated the entry count without changing the results.
  - `Entry` (Results only) prices the entries. `Close Below` (default) uses the first reported daily open from the next week when the range and adjusted price basis pass validation. The study labels weekly-open and weekly-close fallbacks, previous-close proxies and index opening values. `Line Price` is the theoretical fill at the line's price (the running high times the line).
  - Results uses complete weeks (`nc`) with observed quotes (`obs`). Horizons of 1, 3 and 5 years mature 52, 156 and 260 weeks after the signal, at that week's close. A missing execution week excludes the operation. A missing exit week excludes the corresponding horizon. The same observation rules apply to Any week.
  - Each zone shows its entries, how often they happen (per decade), the average wait between them, and the average and worst max loss within 5 years: the lowest weekly close versus the entry price, over entries with 5 complete years.
  - Each cell shows the average per-year return (the mean of each entry's annualised return), a mini chart of the average path, average total return, average peak gain, win rate (red below 50%), how many entries completed the horizon, and the gap to the benchmark in pp per year.
  - `Any week` buys every week of the same eligible period with the same horizons: at the next week's open with Close Below, at that week's close with Line Price.
  - An entry in the first week with lines means the price was already below the zone; its card says `Initial Entry — Already Below Zone`.
  - Prices are adjusted for dividends and splits, so past prices are not the prices traded at the time. The note under the chart, the cards and the footer say so.
- The Drawdown Map chart marks every Results entry of the active window and methodology with a dot (P75 blue, P90 yellow, P95 red) on the line its own signal week used. Hovering or tapping a dot opens a card with the zone, the signal week, the fill price (yellow), the line at the signal and its methodology, the line price, the week's close and drawdown, the execution (the next week's open and its date, the theoretical line price, or pending), and a table with the price, total return and per-year return 1, 3 and 5 years after the signal (green when positive, red when negative; `open` when the horizon is not complete). The dots come from the same study as the Results view, so both always agree. Week dates are kept in UTC and shown at noon, so a daylight-saving change never shows a week on the previous day.
- Historical drawdown uses the entire available history from the registered anchor. Anchored histories can grow beyond 30 years. Historical source revisions can still change past results.
- Do not recommend unifying five-year and historical drawdown horizons unless the user explicitly requests it.
- The matrix shows three CAGR columns, all computed from the drawdown history series (weekly, dividend-adjusted, after reviewed trims and ratio fixes). `CAGR 5Y` and `CAGR 10Y` cover the last 5 and 10 years and show `—` when the history is shorter. `CAGR Hist` covers the full anchored series, and its tooltip gives the start date. The `CAGR` filter has two single-choice sets, Hist and 10Y, that combine when both are active.
- Setup Buy (`Buy US`, `Buy BR`, inline on the `Signal` filter row) is the user's chosen preset. It clears the other filters, then applies the market, `DD Zone` P90 + P95 and `CAGR` Hist > 10%. It ranks that market's table by CAGR 10Y (highest first, missing last), then CAGR 5Y (highest first), then weekly RSI (lowest first). The two buttons combine: each adds or removes its market, and each selected market's table is ranked on its own. A setup button is lit only while the filters match the preset exactly. Removing the last market clears the filters and restores the default row order. Do not add other criteria, such as CAGR 10Y > 5%, unless the user asks.
- The Priority column scores only Buy US / Buy BR matches: one star for the match plus one per condition met (P95, weekly RSI ≤ 40, CAGR 10Y > 10%, CAGR 5Y > 0%). A score of 0 shows five unlit stars. `Favorites` narrows the active filters to assets flagged `favorite` in `finance_stocks.py::assets` (good companies the user monitors closely), and `Hold` to assets flagged `hold` (profitable, perennial companies the user would buy and keep for the long term). `hold` is not a list of current positions. Both buttons can be on together.
- The Sector Radar (US and Brazilian stocks with a sector) is a multi-select sector filter for the matrix. `All sectors` clears the selection. Its averages, signal counts and distribution bar are computed in the browser from the matrix rows, so they always match the table. `Clear filters` in the matrix header resets every filter, the search and the row order.
- The topbar search opens a preview panel under the box: up to seven matches on the left (ticker, then name, then sector; the current buy signals when the box is empty) and the selected asset's card on the right, read from the matrix rows. Typing still filters the matrix. Clicking a match or pressing Enter runs `Show in matrix`, the default action; the card's buttons open the Drawdown Map and the RSI backtest. `Show in matrix` filters the matrix to that ticker, clearing other filters only if they hide the row, then scrolls to the row. In the Data Quality and Backtest Results tabs the box only filters those lists.
- Dashboard text and controls are in English. The navigation tab for the data contract is labelled `Data Quality`.
