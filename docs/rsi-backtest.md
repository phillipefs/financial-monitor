# RSI backtest: per-asset report and Backtest Results tab

- Entries and aggregates: `_build_rsi_backtest` in `generate_dashboard.py` (payload `DD_DATA[key].bt`).
- Per-asset report (modal): `BACKTEST_SCRIPT` / `BACKTEST_CSS`.
- The report Filter's entry-rule re-runs: `_entry_rule_runs`, written by `_write_backtest_runs` to `backtest_runs/` beside the HTML, one script per asset (`window.BACKTEST_RUNS` maps each asset to its file). The folder is not versioned; the Pages artifact copies it.
- Consolidated tab: `BACKTEST_RESULTS_SCRIPT` / `BACKTEST_RESULTS_CSS`, with `_tag_signal_zones` writing each entry's Walk-Forward zone.

## Entry rule

- An entry is the first week whose rounded weekly RSI(14) is at or below the asset's buy threshold (and, where set, the in-progress monthly RSI at or below the monthly cap); consecutive weeks inside the zone are one entry.
- No entry starts in the first 52 weeks of a history (`RSI_WARMUP_WEEKS`): the weekly RSI starts with the history and is still settling. At 52 weeks it is about 0.2 points from its settled value; at 26 weeks, 17.7% of zone weeks were clearly out of the zone. A zone that began inside the warm-up is not a new entry when it ends.
- Entries in the first 13 months of a history have no monthly RSI yet and show only the weekly RSI.
- Per-asset gates narrow the zone, with the live signal's rule: `buy_mensal` (the in-progress monthly RSI at or below it, `monthly_cap`) and `risk_d1` (RiskD1 at the week's close, on two decimals, at or below it, `risk_cap`; `_risk_gate_open`). A week the gate fails is outside the zone, so an entry starts at the first week both the RSI and the gate pass, and the gate failing and passing again inside an RSI zone makes a new entry. The RiskD1 gate reads the 4-decimal score each fill stores (`risk`), so a gated entry never shows above the cap. A week without the monthly RSI or the RiskD1 score has no entry; a run without the asset's RiskD1 adds a `RISK_GATE_NO_SCORE` warning to Data Quality. Scaled fills do not check the gates.
- Up to two scaled fills, each 10% below the previous fill; every horizon restarts at the last fill. The report's Methodology section states the full rules.

## Per-asset report

- **Header:** the asset's name and ticker, then `Setup`: its own entry rule as chips, `RSI W ≤` the weekly level, plus `RSI M ≤` the monthly cap (`buy_mensal`) and `RiskD1 ≤` the gate (`risk_d1`) where set (SOJA3: `RSI W ≤ 30 + RSI M ≤ 40`; the Ibovespa: `RSI W ≤ 35 + RiskD1 ≤ 0.40`). The Filter's tests leave it as is.
- **Entry cell:** the operation's month, its status (`ongoing` with the weeks observed, or 5y / 10y complete), the number of fills when there is more than one, and `Avg price` in green: the average fill price, adjusted for dividends and splits, which every return starts from. `traded`, the average price traded at the time (see the Drawdown Map doc), shows beside it only where later dividends or splits adjusted a kept fill: its traded/adjusted ratio is off 1 by more than 2e-4 (`_traded_points`' tolerance), not where two rounded prices merely differ.
  - Below it, a card per fill: the entry, then the scaled fills with a blue edge. Each shows its week, its adjusted price (the traded one in its tooltip when it differs), the weekly RSI and the in-progress monthly RSI of that week (`RSI 33 · 47`, rounded like the live signal) and the Risk scores at the close of the same week (`D1`, `W1`, each in its band's color). They are the values the matrix's Risk columns showed then (same series and start); a fill before 374 daily or 374 weekly closes shows a dash for that part.
  - A Brazilian stock's fill also shows `Ibov`: the Ibovespa's RiskD1 at the close of that week, from the index's own RiskD1 series (`rks` in the BVSP drawdown entry, one `[score, band]` per week, written by `_weekly_risk_path`). The Filter's `Ibov RiskD1` level reads it (below). Without the Ibovespa in a run it does not show.
  - The 1Y MAE and horizon cells sit in the middle of the row's height.
- **Top section:** a strip with Entries, `Positive at 1Y`, 1Y peak return, 1Y MAE, 1Y edge vs any week and the `Filter` button, then a tile per holding period (1, 2, 3, 5 and 10 years): average and median (in-progress entries at their latest close), the return per year (the mean of each completed entry's annualised return; `open` until one completes), the win rate of the completed holds and how many entries completed the hold.
- **Filter:** the button opens a panel in the page, under the statistics strip, that pushes the tiles down, so the strip stays in view and shows each change; `Close`, the button or Escape close it (a click elsewhere does not). The chosen options show under the button.
  - **Entry rule:** a weekly RSI level (25, 30, 35, 40, `ENTRY_RULE_WEEKLY`, and the asset's own) and a monthly RSI cap (off, 50, 45, 40, `ENTRY_RULE_MONTHLY`, and the asset's own); an asset with a `risk_d1` gate also gets a `RiskD1 gate` row (off or its level), re-run keys `level|cap|gate` (`35||0.4`). It re-runs `_build_rsi_backtest` with that rule, so the entries, their weeks and prices change; it is not a filter on the entries shown. The re-runs load from `backtest_runs/` when the report opens; without the folder the entry rule is off and the menu says so.
  - **Volume at entry:** off by default; `> 1 month`, `> 2 months` or `> 3 months` keeps the operations whose entry week's volume is above every one of the previous 4, 8 or 12 weekly candles (`VOLUME_MONTHS`, `VOLUME_WEEKS_PER_MONTH`). `_build_rsi_backtest` stores it per entry as `vol_m`: how many months the entry week beats (0 to 3), from the weekly volumes of the drawdown bars (the B3 archive's quantity of shares or Yahoo's volume; crypto: Yahoo's, in US$), skipping weeks without volume (none reported or zero), which have no candle. Currencies and `cmc_global` indices have none. An entry without its week's volume or 4 earlier candles has no `vol_m` and never qualifies; an entry in the week in progress counts the volume so far. It judges the operation's entry week only: the scaled fills do not check it, and it combines with the Risk levels (an operation must pass the volume level and keep some fill).
  - **Risk at each fill:** RiskD1 and RiskW1 at 0.90 down to 0.10 (`RISK_FILTER_CUTS`) and, for a Brazilian stock, `Ibov RiskD1`: the Ibovespa's RiskD1 at the close of the fill's week (`rks`, the value its `Ibov` pill shows). A fill (entry or scaled fill) qualifies when its week closed at or below the level, on the two decimals the Risk line shows. With more than one set a fill must pass each; a fill without that score never qualifies.
  - An operation with no kept fill disappears. One with only some is measured from those: `_build_rsi_backtest` stores, per operation and per partial set the levels can keep together, the results from their average price with every horizon from the last kept fill (`rv`, keyed by the kept fills, e.g. `011` for ITUB4's 2020-03 entry at RiskD1 0.48 with both scaled fills at 0.33). For the Ibovespa level, `build_drawdown_data` builds the Ibovespa first and hands its RiskD1 path to each Brazilian stock's backtest and re-runs (`_ibov_risk_lookup`); the payload keeps the asset order. Its row marks the other fills `skipped`, and left-out fills fade on the chart.
  - Each option counts the operations it would keep with the other choices. The browser recomputes the top section from the operations shown, with the generator's formulas and Python's rounding. `Any week` stays the whole history. The filter never waits for the Risk to fall.
  - The Filter opens at the asset's own rule with Risk at `All`, except when the report is opened from the Backtest Results tab (below).
- **Entry rows** show close and peak at 1, 2, 3, 5 and 10 years. Each close cell adds `CAGR`, the close as a yearly rate (over the time elapsed while the horizon runs; a dash before a full year). A cell's tooltip gives only the adjusted entry, close and peak prices behind its percentages.
- **Chart:** each entry is colored by its 2-year close (green positive, red negative, yellow until it completes); clicking a dot moves its operation's row to the top.

## Backtest Results tab

Consolidates every asset's `bt.entries` and recomputes everything in the browser from the operations its Setup builder keeps; the rank and every KPI restart inside them. With no filter, every asset equals its `bt` aggregates.

### Columns and tiles

- Per asset, in this order: win rate (completed holds that closed positive, rounded like the report: one decimal, then an integer), `Average return`, average MAE 1Y, median edge 1Y over `base_12m.med` (the whole history), the Wilson 95% floor of the 1Y win rate (`Confidence`) and the last entry.
- `Average return` shows, at 1, 2, 3, 5 and 10 years, three fixed rows labelled once per asset: average and median (in-progress operations at their latest close, like the report's holding-period tiles) and the return per year (the report's `Avg / Year`: completed operations only; `open` until one completes, `—` without operations). `Total` / `Per yr` picks what the horizon pills sort by.
- The `Asset` column shows the asset's matrix badges under its name, drawn as in the matrix. Hovering or tapping one opens its card (`MATRIX_BADGES_SCRIPT`), never the report.
- The default rank: 1Y win rate, then average 1Y, 2Y and 3Y returns, then operations, then name.
- Each horizon tile shows average, median, per year, win rate and, with a zone or Risk set, the change in win rate, average and per-year return against the pure RSI setup on the same assets and period. That baseline only counts the entries the filter can judge (with a Walk-Forward line; with a Risk score on some fill): otherwise the warm-up years bias it (RiskW1 ≤ 0.30 at 5Y read −43.8 pp against all entries and +8.0 pp against the judgeable ones).

### Setup builder

- `DD zone` keeps an operation by the drawdown at its signal week's close against that week's Walk-Forward Historical lines (`wf_lines`, earlier weeks only, after 5 years of history): `zone` 95 at or below P95, 90 between P95 and P90. P90 and P95 combine. An entry without a line (the first 5 years, a week without a trade) leaves when a zone is set.
- `RiskD1` and `RiskW1` (≤ 0.90 down to 0.10, the report's levels) follow the report's Filter exactly (`riskView`): fills at or below the level on two decimals, a partial operation measured from its kept fills (`rv`), one with none left out. The report's `Ibov RiskD1` and volume levels are not in the tab.
- `Period` filters by the signal year (histogram bars, Shift-click for a range, From/To, presets).
- `History` keeps assets with at least 5–25 years.
- `Assets` picks assets by hand, by Quick select (`favorite` and `hold`, read from the matrix rows) or by badge (the matrix's badges, from `MATRIX_BADGES`; Beat Index is one of them, and each asset holds at most one Safe badge). Quick select groups intersect. Badges match `Any` by default (an asset with at least one selected badge) or `All` (every one), and an asset must pass both parts. Picking an asset by hand drops the picks.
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

- Clicking a row opens the asset's report with its Filter at the tab's RiskD1 and RiskW1 levels (the opener carries `data-bt-rd` / `data-bt-rw`). Zone, period and the other filters stay in the tab.
- From the losing operations the opener also carries `data-bt-entry`, and the report selects and scrolls to that operation's row.
- Opened from anywhere else (matrix, search), the report starts at `All`.
- Do not show the "Historical, not predictive" sentence in this tab (owner's decision).
