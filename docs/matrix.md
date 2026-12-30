# RSI Matrix

The main table and its filters (`RESEARCH_V2_SCRIPT`, `MATRIX_COMMAND_SCRIPT`, `RISKZONE_SCRIPT`, `FUNDAMENTALS_SCRIPT`, `SEARCH_PREVIEW_SCRIPT` and the row builder in `generate_dashboard.py`).

## Signals

- Weekly and monthly RSI use the latest data, including the period in progress; the signal can change before the period closes. This is intended (see AGENTS.md guardrails).
- Volume confirmation uses the last closed weekly bar against the previous four completed weeks.
- The expanded row shows `Signal · last 12w` after the daily 14-day strip: green for a week whose close sat in the RSI backtest's buy zone (weekly RSI at or below the buy threshold, with the monthly gate) on the drawdown series (`bt.recent_weeks`). The week in progress takes the row's live signal, so the strip never contradicts the matrix; past weeks can differ from the live readings by an RSI point at the threshold.

## CAGR columns

- `CAGR 5Y`, `CAGR 10Y` and `CAGR Hist` come from the drawdown history series (weekly, dividend-adjusted, after reviewed trims and ratio fixes). 5Y and 10Y cover the last 5 and 10 years and show `—` when the history is shorter; Hist covers the full anchored series and its tooltip gives the start date. One decimal, like every fixed-window CAGR.
- The `CAGR` filter has two single-choice sets, Hist and 10Y, which combine when both are active.

## Risk columns (`RiskD1`, `RiskW1`)

- A port of the Risk indicator by Skywalking2874 (MPL 2.0; the owner's MT5 `RiskIndicator` and `RiskDashboard`) in `risk/metric.py`: `a = (ln(close) − ln(SMA 374)) × i^0.395`, with `i` the bar index from the series' first close, scored between the running extremes of `a` (`hi` from 0, `lo` from 2.5, no look-ahead), from 0 to 1, in bands of 0.1. `python -m unittest risk.test_metric` checks it against a bar-by-bar transcription of the MQL5 `RiskStep`.
- `RiskD1` (after `Zone`) uses the drawdown history's daily dividend-adjusted closes from its first week: same anchor, trims and ratio fixes; CoinMetrics daily closes for crypto with the live Yahoo price as today's close (Yahoo's where crypto falls back to Yahoo); CoinMarketCap's daily caps for `cmc_global` assets.
- `RiskW1` (next to it, last of the Risk group) is the same indicator on the history's weekly closes (the weekly RSI and backtest series, week in progress included) with a 374-week SMA (`RISK_W1_MA`), as MT5 shows it on a W1 chart. It needs about 7.2 years of history.
- The score depends on where the series starts and on the adjustment, so it intentionally differs from MT5, whose broker history starts elsewhere and is not dividend-adjusted. The 0.395 exponent was calibrated on Bitcoin and weighs recent deviations more; an old extreme compresses the scale for good.
- The cell shows only the score, to two decimals, in a pill colored by band (`RISK_PALETTE`): green that grows stronger as risk falls, blue for Neutral (0.5–0.6), then yellow, amber, orange and red. Hovering, or tapping (which pins it instead of expanding the row), opens a popup in the band's color with the band, the score and the price of each level from 1.0 to 0.0 with today's SMA and extremes. Without enough closes it shows `—` and the reason (`rk_na`, `rkw_na`).
- The `Risk` menu has two sets, RiskD1 and RiskW1, grouping the two-decimal score at the MT5 dashboard's alert levels (≤ 0.20, 0.20–0.80, ≥ 0.80). Groups of one set add up; the two sets combine. An asset without a score matches no group of that set.
- Descriptive only: no backtest, not a probability of loss. It stays out of Setup Buy, Priority and the zones.

## Command bar

- One bar: the `Market`, `Signal`, `DD Zone`, `Risk`, `CAGR` and `Fundamentals` menus, then the `Buy US`, `Buy BR`, `Favorites`, `Hold` and `Beat Index` toggles (on a second row below 1540px). Each menu's width follows its label, so it stays fixed when a choice changes.
- Each menu button shows its current choice; a sentence and removable chips under the bar read the active filters back. `Clear filters`, next to the chips, resets every filter, the search and the row order.
- The menus hold the same `.fbtn` buttons `RESEARCH_V2_SCRIPT` binds; `MATRIX_COMMAND_SCRIPT` only opens the menus and fills the readout.

## Setup Buy and Priority

- Setup Buy (`Buy US`, `Buy BR`) is the owner's preset. It clears the other filters, then applies the market, `DD Zone` P90 + P95 and `CAGR` Hist > 10%, and ranks that market's table by CAGR 10Y (highest first, missing last), then CAGR 5Y, then weekly RSI (lowest first).
- The two buttons combine: each adds or removes its market, and each selected market is ranked on its own. A button is lit only while the filters match the preset exactly. Removing the last market clears the filters and restores the default order.
- `Priority` scores only Setup Buy matches: one star for the match plus one per condition met (P95, weekly RSI ≤ 40, CAGR 10Y > 10%, CAGR 5Y > 0%). A score of 0 shows five unlit stars.

## Favorites, Hold and Beat Index

- `Favorites` narrows the active filters to assets flagged `favorite` in `finance_stocks.py::assets` (good companies the owner monitors closely).
- `Hold` narrows to assets flagged `hold` (profitable, perennial companies the owner would buy and keep for the long term). It is not a list of current positions.
- `Beat Index` narrows to stocks whose total-return CAGR beat the local benchmark (Ibovespa or SPY, from `profitability/config.json`) over 5Y, 10Y and the full common history, on the same observed weeks (`_beat_index_matches`). FIIs, BDRs and excluded assets are out.
- The toggles combine with each other and with the menus. Rows carry `data-favorite`, `data-hold` and `data-beat-index`, which other views (the Backtest Results Quick select) read.

## Sector Radar and search

- The Sector Radar (US and Brazilian stocks with a sector) is a multi-select sector filter; `All sectors` clears it. Its averages, signal counts and distribution bar are computed in the browser from the matrix rows, so they always match the table.
- The topbar search opens a preview under the box: up to seven matches (ticker, then name, then sector; the current buy signals when the box is empty) and the selected asset's card, read from the matrix rows. Typing still filters the matrix. Enter or a click runs `Show in matrix`: filter to that ticker, clearing other filters only if they hide the row, then scroll to it. The card's buttons open the Drawdown Map and the RSI backtest. In the Data Quality, Backtest Results and Profitability tabs the box only filters those lists.

## Fundamentals column

- `Fundamentals` (Strategy group, before Priority) shows the conservative 1–5★ rating from `fundamentals.json`; methodology and refresh are described in the [README](../README.md#fundamentals).
- The cell contains only stars. Its tooltip and details dialog explain data limits, freshness, confidence and any funding advisory; the dialog separates actual rating ceilings from advisory risks and shows dimensions, indicator points and period basis (FY, TTM or regulatory date). Proxies (P1) and annual balances carried to TTM (P3) are never labelled as quarterly observations.
- Data Quality shows refresh age (warning after 45 days) and data-limited and not-rated companies. Missing or malformed data leaves the column at `—`. Setup Buy and `Clear filters` clear its filter.
