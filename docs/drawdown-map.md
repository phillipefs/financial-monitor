# Drawdown Map

The drawdown modal (`DRAWDOWN_SCRIPT` / `DRAWDOWN_CSS` in `generate_dashboard.py`; payload built by `_build_dd_entry`). Its Walk-Forward engine is mirrored in Python by `profitability/walkforward.py`; a change to the episode rules must be ported there (`python -m unittest profitability.test_profitability` runs the node parity test).

## Drawdown measures

- The matrix's `DD 5Y` measures drawdown from the most recent peak inside the five-year window.
- The modal shows both the five-year and the historical current drawdown. They are not expected to match, and the two horizons stay separate.
- `Underwater now` and `Longest underwater` (every asset, built by `_underwater_payload` into `uw`) give how long the asset has been below its peak and its longest stretch below a peak, with the peak and recovery months (`Ongoing` while open) and the stretch's maximum drawdown. They are the Long Recovery badge's reading (`_underwater_summary`, see [matrix.md](matrix.md#badges)): the true peak from the whole history, stretches that recovered within the last 20 years or are still open, filled weeks never setting a peak. They do not follow the window buttons.
- The matrix's `Zone` column, the `DD Zone` filter, Setup Buy and Priority use the generator's full-history percentiles (`st`), whatever the modal shows. They move to a window or to Walk-Forward only after a point-in-time backtest of the owner's entry system.

## Windows

- Window buttons: `Historical`, `20Y`, `15Y`, `10Y` and `5Y`, then `Results`. A window recomputes the chart and KPIs in the browser from `DD_DATA` prices.
- Inside a window the drawdown restarts from the window's own running high, as `DD 5Y` does, and worst drawdown, underwater share and CAGR cover only those years.
- A window longer than the asset's history is disabled (14 days of tolerance).
- The window, the view, `Lines`, `Entry` and `Line history` persist while the page is open.
- The chart labels the trough of each past episode below P95 with a green price only (no dot, no prefix). An episode runs from reaching P95 until the drawdown climbs back above P75; when P90 is less than 5 points above P95, reaching P90 also starts one. The price is the current high times the same drawdown, as in the tooltip's "Same DD today". The ongoing episode is not labelled.

## Lines: Walk-Forward and In-Sample

`Lines` picks the P75/P90/P95 lines of the chart, the dots and the Results. The chart opens with In-Sample and the Results with Walk-Forward; each view keeps its own choice.

- **Walk-Forward** rebuilds, week by week, what the selected view showed at the time, from earlier weeks only.
  - `Historical` uses expanding lines: percentiles of every earlier weekly drawdown from the all-time high, after 5 years of history (numpy linear quantile and Python rounding; P50 with JS rounding).
  - An N-year window uses Rolling N: each week's lines are the percentiles of the N-year view as it looked at the previous week's close, with the drawdown restarted at that window's running high; the week's own drawdown is measured from the same window's high. Rolling signals need N full years before the week, with no tolerance.
  - Episodes run over the whole series and the window only filters the entries shown, so no episode restarts at the window's start. New weeks never change past lines or entries.
- **In-Sample** uses fixed percentiles of the selected window, including later weeks (look-ahead). With `Historical` and `Line Price` it reproduces the Results as they were before Walk-Forward existed.
- `Line history` (Walk-Forward chart only, off by default) draws each week's P75/P90/P95 as steps; the tooltip then shows that week's lines.
- The P95 chip, the legend and the dashed lines show today's lines of the chosen methodology, from complete weeks, tagged `expanding`, `rolling NY`, `full history` or `NY window`. The high chip shows the high the drawdown is measured from.

## Results

`Results`, after `5Y`, swaps the chart for an entry study at the same height: rows P75, P90 and P95, plus an `Any week` benchmark row.

- P90/P95 episodes start when the weekly close drawdown reaches P90 and end when it climbs back above P75. Their entries are the first week at or below P90 and the first week at or below P95, which can be the same week. P75 runs its own episodes, from the first week at or below P75 until the drawdown climbs back above P50. With Walk-Forward each week uses its own lines.
- Entries are detected on the weekly close, never on intraweek lows. Lows were tested and rejected: shallow wicks, quick re-entries and bad Yahoo prints inflated the entry count without changing the results.
- `Entry` prices the entries:
  - `Close Below` (default) uses the first reported daily open of the next week when the range and the adjusted price basis pass validation. The study labels weekly-open and weekly-close fallbacks, previous-close proxies and index opening values.
  - `Line Price` is the theoretical fill at the line's price (the running high times the line).
- Results use complete weeks (`nc`) with observed quotes (`obs`). Horizons of 1, 3 and 5 years mature 52, 156 and 260 weeks after the signal, at that week's close. A missing execution week excludes the operation; a missing exit week excludes that horizon. `Any week` follows the same rules.
- Each zone shows its entries, their frequency (per decade), the average wait between them, and the average and worst max loss within 5 years (lowest weekly close against the entry price, over entries with 5 complete years).
- Each cell shows the average per-year return (the mean of each entry's annualised return), a mini chart of the average path, average total return, average peak gain, win rate (red below 50%), how many entries completed the horizon, and the gap to the benchmark in pp per year.
- `Any week` buys every week of the same eligible period with the same horizons: at the next week's open with `Close Below`, at that week's close with `Line Price`.
- An entry in the first week with lines means the price was already below the zone; its card says `Initial Entry — Already Below Zone`.

## Entry dots

The chart marks every Results entry of the active window and methodology with a dot (P75 blue, P90 yellow, P95 red) on the line its own signal week used. The dots come from the same study as the Results view, so both always agree.

Hovering or tapping a dot opens a card with the zone, the signal week, the fill price and the `Price at fill` traded at the time, the line at the signal and its methodology, the line price, the week's close and drawdown (each with its traded `Price`), the execution (next week's open and date, the theoretical line price, or pending), and a table of traded price, adjusted price, total and per-year return 1, 3 and 5 years after the signal (`open` while a horizon is incomplete).

Week dates are kept in UTC and shown at noon, so a daylight-saving change never shows a week on the previous day.

## Adjusted and traded prices

- Prices are adjusted for dividends and splits, so past prices are not the prices traded at the time; the note under the chart, the cards and the footer say so. Returns and every statistic use adjusted prices.
- Wherever a past adjusted price appears (chart tooltip, entry cards), `Price` also shows the price traded at the time (in the RSI backtest report, `traded`, only where it differs from the adjusted price): the adjusted price times the traded/adjusted ratio in force on its session. The payload carries that ratio as change points (`tf`: days from the start and ratio), one per ex-date or split.
- Reviewed Brazilian histories use the exchange's nominal close (the predecessor ticker's price before a conversion). Yahoo histories rebuild Yahoo's raw close from the adjusted close and dividends and undo later splits, except that a Brazilian history on Yahoo uses the exchange's nominal close wherever the archive has the instrument. Crypto and market-cap indices trade at the chart's price.
