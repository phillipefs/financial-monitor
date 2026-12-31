# RSI backtest: per-asset report and Backtest Results tab

- Entries and aggregates: `_build_rsi_backtest` in `generate_dashboard.py` (payload `DD_DATA[key].bt`).
- Per-asset report (modal): `BACKTEST_SCRIPT` / `BACKTEST_CSS`.
- Consolidated tab: `BACKTEST_RESULTS_SCRIPT` / `BACKTEST_RESULTS_CSS`, with `_tag_signal_zones` writing each entry's Walk-Forward zone.

## Entry rule

- An entry is the first week whose rounded weekly RSI(14) is at or below the asset's buy threshold (and, where set, the in-progress monthly RSI at or below the monthly cap); consecutive weeks inside the zone are one entry.
- No entry starts in the first 52 weeks of a history (`RSI_WARMUP_WEEKS`): the weekly RSI starts with the history and is still settling. At 52 weeks it is about 0.2 points from its settled value; at 26 weeks, 17.7% of zone weeks were clearly out of the zone. A zone that began inside the warm-up is not a new entry when it ends.
- Entries in the first 13 months of a history have no monthly RSI yet and show RSIW only.
- Up to two scaled fills, each 10% below the previous fill; every horizon restarts at the last fill. The report's Methodology section states the full rules.

## Per-asset report

- **Buy price cell:** under the price traded at the time, the weekly RSI and the in-progress monthly RSI of the entry week (`RSIW 33 · RSIM 47`, rounded like the live signal), then the Risk scores at the close of the same week (`RiskD1 0.12 · RiskW1 0.30`, each in its band's color); the same lines repeat under each scaled fill. They are the values the matrix's Risk columns showed then (same series and start). A fill before 374 daily or 374 weekly closes has no value for that part.
- **Risk cards** (`RiskD1`, `RiskW1`, after `1Y Avg Edge vs Any Week`) filter the report at 0.50, 0.40, 0.30 or 0.20:
  - A fill (entry or scaled fill) qualifies when its week closed at or below the level, on the two decimals the Risk line shows. With both cards set a fill must pass both; a fill without that score never qualifies.
  - Each option counts the operations it would keep with the other card's choice.
  - An operation with no kept fill disappears. One with only some is measured from those: `_build_rsi_backtest` stores, per operation and per partial set the two menus can keep together, the results from their average price with every horizon from the last kept fill (`rv`, keyed by the kept fills, e.g. `011` for ITUB4's 2020-03 entry at RiskD1 0.48 with both scaled fills at 0.33). Its row marks the other fills `skipped`, and left-out fills fade on the chart.
  - The browser recomputes every card and the holding-period table from the operations shown, with the generator's formulas and Python's rounding. `Any week` stays the whole history. The filter never waits for the Risk to fall.
  - Both cards open at `All`, except when the report is opened from the Backtest Results tab (below).
- **Entry rows** show close and peak at 1, 2, 3, 5 and 10 years. Each close cell adds `CAGR`, the close as a yearly rate (over the time elapsed while the horizon runs; a dash before a full year). A cell's tooltip gives only the adjusted entry, close and peak prices behind its percentages.
- **Average Return by Holding Period** has the same five rows. `Entries` reads completed/total (`13/15`). `Average Return` and `Median Return` include in-progress entries at their latest close; `Avg / Year` is the mean of each completed entry's annualised return (in-progress entries left out).
- **Chart:** each entry is colored by its 2-year close (green positive, red negative, yellow until it completes); clicking a dot moves its operation's row to the top.

## Backtest Results tab

Consolidates every asset's `bt.entries` and recomputes everything in the browser from the operations its Setup builder keeps; the rank and every KPI restart inside them. With no filter, every asset equals its `bt` aggregates.

### Columns and tiles

- Per asset, in this order: win rate (completed holds that closed positive, rounded like the report: one decimal, then an integer), `Average return`, average MAE 1Y, median edge 1Y over `base_12m.med` (the whole history), the Wilson 95% floor of the 1Y win rate (`Confidence`) and the last entry.
- `Average return` shows, at 1, 2, 3, 5 and 10 years, three fixed rows labelled once per asset: average and median (in-progress operations at their latest close, like the report's holding-period table) and the return per year (the report's `Avg / Year`: completed operations only; `open` until one completes, `—` without operations). `Total` / `Per yr` picks what the horizon pills sort by.
- The `Asset` column shows the asset's matrix badges under its name, drawn as in the matrix. Hovering or tapping one opens its card (`MATRIX_BADGES_SCRIPT`), never the report.
- The default rank: 1Y win rate, then average 1Y, 2Y and 3Y returns, then operations, then name.
- Each horizon tile shows average, median, per year, win rate and, with a zone or Risk set, the change in win rate, average and per-year return against the pure RSI setup on the same assets and period. That baseline only counts the entries the filter can judge (with a Walk-Forward line; with a Risk score on some fill): otherwise the warm-up years bias it (RiskW1 ≤ 0.30 at 5Y read −43.8 pp against all entries and +8.0 pp against the judgeable ones).

### Setup builder

- `DD zone` keeps an operation by the drawdown at its signal week's close against that week's Walk-Forward Historical lines (`wf_lines`, earlier weeks only, after 5 years of history): `zone` 95 at or below P95, 90 between P95 and P90. P90 and P95 combine. An entry without a line (the first 5 years, a week without a trade) leaves when a zone is set.
- `RiskD1` and `RiskW1` (≤ 0.50 / 0.40 / 0.30 / 0.20) follow the report's cards exactly (`riskView`): fills at or below the level on two decimals, a partial operation measured from its kept fills (`rv`), one with none left out.
- `Period` filters by the signal year (histogram bars, Shift-click for a range, From/To, presets).
- `History` keeps assets with at least 5–25 years.
- `Assets` picks assets by hand, by Quick select (`favorite` and `hold`, read from the matrix rows) or by badge (the matrix's five badges, from `MATRIX_BADGES`; Beat Index is one of them). Quick select groups intersect. Badges match `Any` by default (an asset with at least one selected badge) or `All` (every one), and an asset must pass both parts. Picking an asset by hand drops the picks.
- Each control has its own accent color.
- Each menu option counts the operations it would keep with the other filters, Evidence and Confidence included; `History` counts the assets the table would show.

### Below the KPIs

- Market pills; `Evidence` (minimum completed 1Y operations: 3+, 5+, 10+) and `Confidence` (the Wilson floor as its column shows it: ≥ 40, 50 or 60%), as segmented buttons whose tooltips count the assets each option keeps.
- `Clear filters` resets the Setup builder, Evidence and Confidence; the market pills stay.

### Losing operations

- `N losing` on each horizon tile and `N lost` in each win-rate cell (one asset) open a dialog with the completed holds that closed at or below zero among the operations shown.
- It has a tab per horizon, the average close, peak and worst dip, the losing share by signal year and a row per operation: signal (RSI, fills kept), zone and Risk at the signal, the shorter horizons, peak, worst dip and close.
- Identify an operation by its index in `bt.entries` or its `entry_date`, never by its month: an asset can have two entries in the same month.

### Opening the report

- Clicking a row opens the asset's report with its RiskD1 and RiskW1 cards at the tab's levels (the opener carries `data-bt-rd` / `data-bt-rw`). Zone, period and the other filters stay in the tab.
- From the losing operations the opener also carries `data-bt-entry`, and the report selects and scrolls to that operation's row.
- Opened from anywhere else (matrix, search), the report starts at `All`.
- Do not show the "Historical, not predictive" sentence in this tab (owner's decision).
