# Financial Monitor Agent Guide

A static market dashboard. `generate_dashboard.py` collects prices (Yahoo Finance, CoinMetrics, CoinMarketCap), computes RSI signals, drawdowns, backtests and rankings, and writes `dashboard.html`; GitHub Actions publishes it to GitHub Pages. The READMEs are in Portuguese; the dashboard and `docs/` are in English.

## Rules

- `generate_dashboard.py` is the source; `dashboard.html` is generated output. Do not edit `dashboard.html` by hand unless the user asks for a generated HTML patch.
- Layout changes the user wants to see first go into an untracked prototype HTML (for example `prototipo.html`) built from the generated page. The generator never reads it; port the approved version into `generate_dashboard.py`, validate, then delete the prototype.
- Keep unrelated user changes intact. Check `git status --short` before and after edits.
- Prefer narrow, verifiable changes, and run the smallest useful validation for the files touched (see Validation).
- Dashboard text and controls are in English. The data-contract tab is labelled `Data Quality`.
- Files use CRLF (`core.autocrlf=true`); a scripted edit must keep CRLF.
- `finance_stocks.py::assets` is the canonical asset universe and holds the per-asset flags. Derive counts and lists from it; never hardcode totals.
- To add an asset, or to move a Brazilian stock onto the reviewed B3 history, use the `add-asset` skill (`.agents/skills/add-asset/SKILL.md`). It covers the `finance_stocks.py` entry, the Fundamentals model in `fundamentals/overrides.json`, the drawdown anchor, the B3 review and the owner's approvals before publishing.
- Keep the docs current. A change to a feature's behavior updates its doc (see Docs) in the same change, and anything that no longer holds is deleted, not marked as historical. Validation results and dated counts go in the commit message, not in the docs. Edit this file only for rules every session needs.

## Repo map

| Area | Where |
|---|---|
| Asset universe, flags, RSI and signals | `finance_stocks.py` |
| Crypto prices (CoinMetrics) | `onchain.py` |
| Generator: data, payload and the page's CSS/JS constants | `generate_dashboard.py` (about 15k lines) |
| Matrix | `RESEARCH_V2_SCRIPT`, `MATRIX_COMMAND_SCRIPT`, `MATRIX_BADGES_SCRIPT`, `RISKZONE_SCRIPT`, `FUNDAMENTALS_SCRIPT`, `SEARCH_PREVIEW_SCRIPT` |
| Drawdown Map | `DRAWDOWN_SCRIPT`, `_build_dd_entry` |
| RSI backtest report and Backtest Results tab | `BACKTEST_SCRIPT`, `BACKTEST_RESULTS_SCRIPT`, `_build_rsi_backtest`, `_tag_signal_zones` |
| Data Quality tab | `DATA_CONTRACT_SCRIPT`, `_build_data_contract` |
| Profitability tab | `PROFITABILITY_SCRIPT`; methodology in `profitability/` |
| Risk indicator | `risk/metric.py` |
| Brazilian B3 history and FII distributions | `br_history/`, `database/`, `drawdown_anchors.json` |
| Stored Ibovespa bars (its 1994 start) | `index_history/` |
| Fundamentals rating | `fundamentals/`, `fundamentals.json`; each company's model in `fundamentals/overrides.json` |
| Production | `.github/workflows/` |

## Docs

Read the doc before changing its area.

- [docs/data-sources.md](docs/data-sources.md): sources and fallbacks, per-asset price fixes, weekly grid and anchors, data-quality notes.
- [docs/drawdown-map.md](docs/drawdown-map.md): windows, Walk-Forward and In-Sample lines, Results, entry dots, traded prices.
- [docs/rsi-backtest.md](docs/rsi-backtest.md): entry rule, the per-asset report and its Filter, the Backtest Results tab.
- [docs/matrix.md](docs/matrix.md): signals, CAGR and Risk columns, command bar, Setup Buy, Priority, Favorites/Hold/Beat Index, badges, Sector Radar, search, Fundamentals column.
- [br_history/README.md](br_history/README.md): the B3 archive, per-asset review, promotion, FNET distributions.
- [profitability/README.md](profitability/README.md): Profitability layout, formulas, versions and validation.
- [README.md](README.md): setup, GitHub Pages, Fundamentals methodology and refresh.
- `.agents/skills/add-asset/SKILL.md`: adding an asset.

## Validation

- After Python changes: `python -m py_compile generate_dashboard.py`.
- After generator changes: `python generate_dashboard.py` (about 2–3 minutes, needs network). It may update `dashboard.html` and the snapshot histories; local runs persist `snapshot_history.json` and `signal_history.json` only with `FM_PERSIST_HISTORY=1`.
- `risk/`: `python -m unittest risk.test_metric`.
- `profitability/` or the Drawdown Map's episode logic: `python -m unittest profitability.test_profitability` (includes the node parity test). After a methodology change, also `python -m profitability.audit` and `python -m profitability.diagnostics` on the generated page, with outputs outside the repository.
- `br_history/`: `python -m unittest br_history.test_history`.
- Browser numbers must match the Python side. For scripted UI checks, headless Edge (`--dump-dom`, `--screenshot`) works; its minimum window is about 500px, so check mobile inside a 390px iframe.

## Guardrails

Owner decisions. Do not reverse or recommend reversing them unless the user asks.

- **Live RSI.** Weekly and monthly RSI use the latest data, including the period in progress, so a signal can change before the period closes. Do not call it "unconfirmed" or "provisional", do not add an `OPEN_WEEKLY_BAR` warning, and do not recommend waiting for a closed bar. Volume confirmation uses the last closed week against the previous four.
- **Drawdown horizons.** `DD 5Y` (from the recent peak inside five years) and the historical drawdown stay separate; do not recommend unifying them.
- **Zones.** The matrix `Zone` column, the `DD Zone` filter, Setup Buy and Priority use the generator's full-history percentiles (`st`). Moving them to a window or to Walk-Forward needs a point-in-time backtest of the owner's entry system first.
- **Weekly close.** Drawdown Map entries are detected on the weekly close; intraweek lows were tested and rejected.
- **Setup Buy** is fixed: market, `DD Zone` P90 + P95 and `CAGR` Hist > 10%, ranked by CAGR 10Y, CAGR 5Y, then weekly RSI. Do not add criteria.
- **Flags.** `favorite` means monitored closely; `hold` means a company the owner would buy and keep. `hold` is not a list of positions. Add flags only when asked.
- **Risk** (`RiskD1`, `RiskW1`) is descriptive: it stays out of Setup Buy, Priority and the zones, and it intentionally differs from MT5 (different start, dividend-adjusted). The one exception is the per-asset `risk_d1` entry gate the owner sets in `finance_stocks.py` (like `buy_mensal`; the Ibovespa at 0.40): it gates that asset's signal and backtest entries. Add it to other assets only when asked.
- **Backtest parity.** The Backtest Results tab and the report's Filter recompute in the browser with the generator's formulas and Python's rounding; their Risk filter must stay identical to the report's `riskView`. The Backtest Results tab does not show the "Historical, not predictive" sentence.
- **Profitability** describes past results with no demonstrated predictive ability: say so wherever its scores appear, and never call non-overlapping holding periods independent observations. Compute its metrics in Python, not while filtering in the browser. `profitability/config.json` is versioned and its changes need the audit and diagnostics. Do not lower the episode or population minimums, pool markets or fill a missing zone with zero. Badges never change scores.
- **Fundamentals** uses only filed statements and regulatory data (CVM, SEC EDGAR, BCB IF.data) and is independent of prices, RSI, Setup Buy, Priority, zones and flags. Methodology changes need the owner's approval. Preserve the frozen `fundamentals-v1.2` tag, specs and manifests; later approved changes go in `fundamentals/methodology_revisions.json`, verified by `fundamentals/freeze/runtime_candidate.json`. A new company's entry in `fundamentals/overrides.json` (model, bank, insurer, identity) is not a methodology change: add it and reseal it as the `add-asset` skill says. A local refresh is not a promotion.
- **Data.** A disclosed fallback is traceability, not an error. Values behind a data-quality note are not corrected. An anchor changes only with evidence, at least 40 observed weeks, the before-and-after risk metrics and the owner's approval.
- **Production cadence.** The `schedule` block in `.github/workflows/update-dashboard.yml` is the source of truth and is enabled on purpose: do not recommend disabling it or moving cadence elsewhere. GitHub can start scheduled runs hours late; that is expected.

## Production

- `update-dashboard.yml` (schedule, push, `workflow_dispatch`) and `update-dashboard-with-fundamentals.yml` (monthly and `workflow_dispatch`) both call `.github/workflows/_dashboard-pipeline.yml`. Only the second refreshes Fundamentals; see the README for its commit, cache and restore rules.
- Pushes to `main` or `master` run the workflow and deploy to GitHub Pages.
- Production sets `FM_PERSIST_HISTORY=1` and commits `snapshot_history.json` and `signal_history.json`.
- The Pages artifact also carries `backtest_runs/`, the report Filter's entry-rule re-runs written beside `dashboard.html`; the folder is not versioned.
- The SEC contact secret (`FM_SEC_USER_AGENT`) is sent only to sec.gov.

## Shared skills

- `.agents/skills/` is the canonical source. `.codex/skills/<name>/` holds a full copy (`SKILL.md` and `agents/openai.yaml`); `.claude/skills/<name>/` holds only `SKILL.md`.
- Edit skills only in `.agents/skills/`, then copy by hand: `cp .agents/skills/<name>/SKILL.md .claude/skills/<name>/` and `cp -r .agents/skills/<name>/. .codex/skills/<name>/`; check with `diff -r .agents/skills/<name> .codex/skills/<name>`.
- Validate a changed skill with `python C:\Users\phill\.codex\skills\.system\skill-creator\scripts\quick_validate.py <skill-folder>` when available.
