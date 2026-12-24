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
- Assets flagged `rebuild_adjusted` in `finance_stocks.py::assets` (XPML11 as of Dec 2026) skip Yahoo's auto-adjusted bars, which are broken for them, and use Yahoo raw daily close plus dividends rebuilt into weekly and monthly bars, for both RSI and drawdown. On clean series this matches Yahoo's adjusted close exactly. The Data Contract shows it as `Rebuilt adjusted close`.
- Assets with `ratio_breaks` in `finance_stocks.py::assets` (JBSS32 and UGPA3 as of Dec 2026) have Yahoo series that change price scale on a day with no adjustment. `fix_price_history` multiplies the OHLC of every bar that ends on or before each break day by its factor and divides the volume by it. A bar that straddles the break keeps Yahoo's post-break close. The fix applies to RSI, `DD 5Y`, historical drawdown and the backtest. `history_start` drops older bars whose prices are unreliable (UGPA3 before Sep/2011; CGRA4 and RIAA3 before 17 Jan 2000, where Yahoo repeats a zero-volume price 7-10x the first real trade; VULC3 before 15 Jun 2007, where Yahoo's prices are broken; FRAS3 before 8 Jan 2014, when the ON class barely traded; KEPL3 before 2008, which spans years of a repeated zero-volume price and the 2007 recapitalization; EQPA3 before 23 Apr 2013, where zero-volume prices up to 2x the first real trade survive the automatic break trim). Each factor is measured against an independent price, such as the NYSE listing times USD/BRL, not only the one-day jump. The Data Contract shows it as `Auto-adjusted close + ratio fix`, or `Auto-adjusted close + start trim` for an asset with only `history_start`.

## Historical Data Quality

- Older Brazilian equity histories can contain artificial adjustment discontinuities that would distort worst drawdown, CAGR, and drawdown percentiles.
- The generator intentionally trims the series at the latest detected adjustment break when enough usable history remains.
- Do not remove this cleanup merely to maximize the displayed history length. Validate its effect on historical risk metrics before changing its thresholds or behavior.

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
- The drawdown modal (Drawdown Map) has window buttons: `Historical`, `20 years` and `15 years`. A window recomputes the chart and KPIs in the browser from `DD_DATA` prices. Inside a window, the drawdown restarts from the window's own running high, as `DD 5Y` does, and worst drawdown, P75/P90/P95, underwater share and CAGR cover only those years. Windows longer than the asset's history are disabled. The choice persists while the page is open. The drawdown chart labels the trough of each past episode below P95 with a green price only, with no dot and no prefix, to save space. An episode runs from reaching P95 until the drawdown climbs back above P75. When P90 is less than 5 points above P95, reaching P90 also starts an episode. The price is the current high times the same drawdown, as in the tooltip's "Same DD today". The ongoing episode is not labelled. The matrix's `Zone` column, the `DD Zone` filter and Setup Buy still use the full-history percentiles. Do not switch them to a window without a point-in-time backtest of the user's entry system (see the zone entry study).
- The Drawdown Map's `Results` button, after `15 years`, swaps the drawdown chart for an entry study at the same height. It has three rows, P75, P90 and P95. P90/P95 episodes start when the weekly close drawdown reaches P90 and end when it climbs back above P75; their entries are the first week at or below P90 and the first week at or below P95, which can be the same week. P75 runs its own episodes, from the first week at or below P75 until the drawdown climbs back above its median (P50). Entries are detected on the weekly close and fill at the line's price (the running high times the line), as a limit order resting on the line would, so a week that closes below the line still pays the line price. Entries are not detected on intraweek lows: that variant was tested in Dec 2026 and rejected, because shallow wicks, quick re-entries and bad Yahoo prints inflated the entry count without changing the results. Each entry is followed for 1, 3 and 5 years of weekly closes and counts only once that horizon is complete; entries with no complete year are shown as still open. Each cell shows the average per-year return (annualised entry by entry), a mini chart of the average path after entry, average total return, average peak gain and win rate (share of entries with a positive return at the end, shown in red below 50%). Max down is the deepest close within 5 years after entry, including the entry week's close, as an average and as the worst case, over entries with the full 5 years. The study follows the active window's P75/P90/P95, so it changes with `Historical`, `20 years` and `15 years`; the matrix's `Zone` column, the `DD Zone` filter and Setup Buy keep the full-history percentiles. The lines come from the same history they are tested on, so the results are in-sample and the footer says so.
- The Drawdown Map chart marks every Results entry of the active window with a dot on its line (P75 blue, P90 yellow, P95 red), at the fill price. Hovering or tapping a dot opens a card with the zone, the entry week, the entry price (yellow), the drawdown of that week's close, and a table with the price, total return and per-year return 1, 3 and 5 years later (green when positive, red when negative; `open` when the horizon is not complete). The dots come from the same `entryStudy` as the Results view, so both always agree. Week dates are anchored at noon so a daylight-saving change never shows a week on the previous day.
- Historical drawdown requests up to 30 years but displays the actual available history when an asset has less data.
- Do not recommend unifying five-year and historical drawdown horizons unless the user explicitly requests it.
- The matrix shows three CAGR columns, all computed from the drawdown history series (weekly, dividend-adjusted, after break trims and ratio fixes). `CAGR 5Y` and `CAGR 10Y` cover the last 5 and 10 years and show `—` when the history is shorter. They are never computed over a partial window. `CAGR Hist` covers the whole series, up to 30 years, and its tooltip gives the start date. The `CAGR` filter has two single-choice sets, Hist and 10Y, that combine when both are active.
- Setup Buy (`Buy US`, `Buy BR`, inline on the `Signal` filter row) is the user's chosen preset. It clears the other filters, then applies the market, `DD Zone` P90 + P95 and `CAGR` Hist > 10%. It ranks that market's table by CAGR 10Y (highest first, missing last), then CAGR 5Y (highest first), then weekly RSI (lowest first). The two buttons combine: each adds or removes its market, and each selected market's table is ranked on its own. A setup button is lit only while the filters match the preset exactly. Removing the last market clears the filters and restores the default row order. Do not add other criteria, such as CAGR 10Y > 5%, unless the user asks.
- The Priority column scores only Buy US / Buy BR matches: one star for the match plus one per condition met (P95, weekly RSI ≤ 40, CAGR 10Y > 10%, CAGR 5Y > 0%). A score of 0 shows five unlit stars. `Favorites` narrows the active filters to assets flagged `favorite` in `finance_stocks.py::assets` (good companies the user monitors closely), and `Hold` to assets flagged `hold` (profitable, perennial companies the user would buy and keep for the long term). `hold` is not a list of current positions. Both buttons can be on together.
- The Sector Radar (US and Brazilian stocks with a sector) is a multi-select sector filter for the matrix. `All sectors` clears the selection. Its averages, signal counts and distribution bar are computed in the browser from the matrix rows, so they always match the table. `Clear filters` in the matrix header resets every filter, the search and the row order.
- The topbar search opens a preview panel under the box: up to seven matches on the left (ticker, then name, then sector; the current buy signals when the box is empty) and the selected asset's card on the right, read from the matrix rows. Typing still filters the matrix. Clicking a match or pressing Enter runs `Show in matrix`, the default action; the card's buttons open the Drawdown Map and the RSI backtest. `Show in matrix` filters the matrix to that ticker, clearing other filters only if they hide the row, then scrolls to the row. In the Data Quality and Backtest Results tabs the box only filters those lists.
- Dashboard text and controls are in English. The navigation tab for the data contract is labelled `Data Quality`.
