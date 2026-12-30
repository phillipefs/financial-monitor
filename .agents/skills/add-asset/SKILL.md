---
name: add-asset
description: Add an asset (stock, unit, FII, BDR, ETF, index, crypto) to the Financial Monitor dashboard, or move a Brazilian stock onto the reviewed B3 history. Covers the finance_stocks.py entry, the Fundamentals model entry and its seal, the Yahoo-only preview, the drawdown anchor, the B3 ledger fetch, the per-asset review, promotion, the before-and-after audit and the approval gates before publishing.
---

# Add an asset

Use this when the owner asks to add a ticker to the dashboard or to move a Brazilian asset from Yahoo onto the
reviewed B3 history. `docs/data-sources.md` and `br_history/README.md` hold the rules;
this is the order of work. Talk to the owner in Portuguese; dashboard text stays in English.

## Gates

- Commit and push only when the owner asks. Show the before-and-after metrics and wait for approval of the start.
- `favorite` and `hold` only when the owner says so.
- In the frozen Fundamentals runtime, only `fundamentals/overrides.json` changes, and only for the new ticker
  (section 1b): its entry, `no_cogs` when the rule applies, and the `share_class_group` of a sibling share class.
  Methodology files and code stay untouched.
- Keep unrelated changes intact: `git status --short` before and after.

## 1. Entry and Yahoo-only preview (every asset)

1. Confirm Yahoo has the ticker (`yf.download(t, period="max")`) and it is not already in `finance_stocks.py::assets`.
2. Add the entry next to its peers: `ticker`, `name`, `buy`/`sell`/`ultra` copied from peers of the same market and
   industry, `setor` (`Brasil`, `ETF`, `Cripto`...), `industria`.
3. Work folder: `W=tests/br_history_review/add-<TICKER>` (`tests/` is ignored). Save the published baseline with
   `git show HEAD:dashboard.html > $W/dashboard_head.html`.
4. `python -m py_compile finance_stocks.py generate_dashboard.py`, then
   `FM_DASHBOARD_OUTPUT=$PWD/$W/dashboard_yahoo.html python generate_dashboard.py` (about 5 minutes).
5. Read the asset's entry: `python -c "from br_history.audit import payload; e=payload('$W/dashboard_yahoo.html')['KEY']; print(e['start'], e['st'], [(d['code'], d['level']) for d in e['dq']])"`.
   Expect `ANCHOR_REQUIRED` (and `ARCHIVE_PENDING` for Brazil). Look for Yahoo defects and fix them with the
   `finance_stocks.py` flags `docs/data-sources.md` describes, with evidence and the reason in a comment next to
   the flag: a scale change on a day with no event
   (`ratio_breaks`), unreliable early prices (`history_start`), broken auto-adjusted bars (`rebuild_adjusted`),
   `FROZEN_PRICES`, `ILLIQUID_GAP`, `LONG_GAP`.

## 1b. Fundamentals (companies)

The monthly refresh (`update-dashboard-with-fundamentals.yml`, day 1, or its manual run) rates every company in
`finance_stocks.py`; until then the column shows `—`. It stops when a file of the frozen runtime differs from
`fundamentals/freeze/runtime_candidate.json`, so a model entry must be sealed.

1. Choose the model from the business model, never from an expected rating (see the note in `overrides.json`),
   and confirm it with the owner. Copy a peer's entry:
   - no entry for an ordinary company: without one the model follows `industria` (`Utilities` gives `utility`,
     anything else `general`), Materials, Energy and Agribusiness are cyclical, and the ETF, index, crypto,
     commodity and currency sectors are skipped;
   - a `Financials` or `Real Estate` company always gets an entry, so a bank is never rated as `general` by
     omission: `{"model": "general"}` for payments, exchanges, rating agencies, asset managers and brokers (V,
     B3SA3, BLK, IBKR);
   - banks `{"model": "bank"}` (BMGB4, PINE4); insurers `insurer` (CB; PSSA3 adds
     `"variant": "br_no_underwriting"`, no structured underwriting data); insurance holdings `insurance_holding`
     (BBSE3); a holding of one dominant investment `holding_lookthrough` with `lookthrough` and
     `lookthrough_evidence` (ITSA4, BRAP4);
   - malls `{"model": "utility", "variant": "real_assets"}` (MULT3, IGTI11); concessions
     `{"model": "utility", "variant": "concession"}` (MOTV3);
   - FIIs and companies no model fits `{"model": "na", "na_reason": ...}` (KNRI11, BRK-B, MSTR);
   - `cyclical: true` for a cyclical business outside those industries (homebuilders, memory chips);
   - `no_cogs` is a frozen list (`no_cogs.tickers`) with its own rule (`no_cogs.rule`): add only when it applies;
   - leave out what the code assigns: the bank variants `broker` and `holding_nocap`, and the rental and
     homebuilder models.
2. Identity, only when the automatic match fails or is shared:
   - a second share class of a company already listed: the same `share_class_group` in both entries
     (KLBN11/KLBN4), so a class missing from the CVM FCA securities file takes its sibling's CNPJ;
   - a Brazilian ticker missing from the FCA file: `cnpj` and `identity_note` (BPAC11, EQPA3); a BDR that replaced
     a Brazilian listing, rated on its predecessor's CVM history, the same way (JBSS32);
   - a US ticker missing from SEC's company_tickers: `cik`; a company re-registered under a new holding-company
     CIK: `predecessor_ciks` and `identity_note` (BLK, XOM);
   - a bank listed abroad whose capital comes from its Brazilian conglomerate: `ifdata_name` (NU).
3. Add the entry to `tickers` next to its peers (the file keeps CRLF), then record it:
   `python -m br_history.workflow fundamentals-seal` (refuses if any other frozen file changed).
4. `python -m br_history.workflow fundamentals-check TICKER` must show the model and `integrity_ok: true`; for
   Brazil also a `cnpj` (a bank also a `bcb` conglomerate matched as `leader` or `member`). The check does not
   resolve US identities: the refresh reports `no SEC CIK` when it cannot match the ticker.

Then follow 2A or 2B.

## 2A. Yahoo-only assets (non-Brazilian, Brazilian FIIs and BDRs, crypto)

FIIs and BDRs stay on Yahoo: B3's ledger has no fund or underlying-company distributions. Crypto uses CoinMetrics
when the asset is available there (`docs/data-sources.md`).

A FII also needs its distributions, which Yahoo lists only from March 2022:

- Add the fund to `br_history/fund_distributions.json` (`cnpj`, `lineage` of ticker and quota ISIN, with `until`/`from`
  for a former ticker, and `"distributions": []`), then run `python -m br_history.funds fetch TICKER` and
  `python -m br_history.funds check TICKER`. Every exchange cash mark after the first year must have a notice, B3's
  recent list must match and Yahoo's yields agree within 1%; a conflicting notice stops the fetch for the owner.
- Use the start `check` gives (the week after which every cash mark of the first year has a notice) as the anchor,
  or the Yahoo start if that is later. In Data Quality, `DISTRIBUTION_COVERAGE` must be info.

1. Register the start in `drawdown_anchors.json` (`anchors`, key without `.SA`) as the preview's `start`. If the
   entry has `WEEKS_REBUILT`, also add the key to `weekly_from_daily`.
2. Regenerate the preview: `ANCHOR_REQUIRED` must be gone. Go to step 3.

## 2B. Brazilian stocks and units: reviewed B3 history

The package in `database/` already holds every instrument's quotes (1995 or listing to its cut). What a new asset
needs is its issuer's corporate actions, fetched from B3, and the review.

1. Issuer roots: the first four letters of the ticker and of any predecessor. A ticker change needs a curated
   lineage in `br_history/lineage.json` with evidence first (see the README).
2. Fetch the whole ledger into a new, empty cache (the ledger is rebuilt from the cache alone; `normalize` refuses a
   cache without the current issuers). About 5 minutes:
   `python -m br_history.events fetch $W/b3_events ROOT --issuers-from database/manifest.json`
3. Package copy and ledger:
   `rm -rf $W/pkg && cp -r database $W/pkg && python -m br_history.events normalize $W/b3_events $W/pkg/manifest.json`
   `python -m br_history.workflow diff-ledger database/events.csv.gz $W/pkg/events.csv.gz --until <archive end>`
   The archive end is the `end` of any rule in `br_history/approved.json`.
   Expect the new issuer and, for other issuers, rows after the archive end only. Explain any other archived change
   (a B3 revision changes published histories) before going on.
4. `python -m br_history.archive build $W/pkg/manifest.json $W/pkg.sqlite --public`
   `python -m br_history.workflow yahoo $W/yahoo_raw`
   `python -m br_history.review $W/pkg.sqlite $W/pkg/manifest.json $W/dashboard_head.html $W/yahoo_raw $W/review --as-of <today> --results`
   (about 5 minutes; every Brazilian asset, so changes to approved ones show up).
5. Read the asset's row in `$W/review/review.csv`: `status`, `issues`, `warnings`, `liquidity_anchor`,
   `ledger_starts`, `candidate_start`, `installment_gaps`, `traded_weeks`.
   - `pending`: report the reasons; the asset stays on Yahoo (2A).
   - `decision`: the owner chooses; promote with `--decision "<owner's words>"`.
   - Warnings do not block, but each one goes to the owner (installment gaps, thin windows, seam).
6. Promote locally (checks the package, refuses a review that changes approved assets, registers the rule and the
   anchor): `python -m br_history.workflow promote $W/pkg $W/review/registry_preview.json TICKER.SA`
7. Regenerate the preview as `$W/dashboard_archive.html`. The entry's source becomes `BovDB + COTAHIST`; its
   `WEEKS_REBUILT` note is normal for archive assets (no `weekly_from_daily` needed).

## 3. Audit and report

1. `python -m br_history.audit $W/dashboard_yahoo.html $W/dashboard_archive.html $W/audit` (use the Yahoo preview
   as the baseline so the asset has a before). Expect 0 critical notes, no failed Results assertion and, apart from
   the new asset, no changed starts in `coverage.csv` and only run-to-run Yahoo noise in metrics (hundredths).
2. `python -m unittest br_history.test_history`; open the asset's Drawdown Map and Results in a browser preview
   and check for JS errors.
3. Report to the owner: start and years (Yahoo versus archive and why), CAGR Hist/10Y/5Y, current and worst
   drawdown, P75/P90/P95, Results entries per zone, data-quality notes, warnings, the Fundamentals model and
   identity (rated at the next monthly refresh), and anything pending (unconfirmed events). Ask for approval.

## 4. Publish (only when the owner asks)

1. Copy the approved preview to `dashboard.html` (or run `python generate_dashboard.py`).
2. Do not list the asset anywhere else: the comment next to each `finance_stocks.py` flag is the record. Update
   `docs/` only if a rule changed.
3. Commit the named files (`finance_stocks.py`, `drawdown_anchors.json`, `br_history/approved.json`,
   `database/events.csv.gz`, `database/manifest.json`, `fundamentals/overrides.json`,
   `fundamentals/freeze/runtime_candidate.json`, `dashboard.html`, docs), push, `gh run watch` the
   `Update dashboard` run and read its log for the asset. Offer the owner a manual run of the Fundamentals
   workflow if the rating should not wait for day 1.
4. Remove `$W` and `.cache/br_history/` files of older manifests.
