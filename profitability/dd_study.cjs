// Runs the dashboard's own Drawdown Map engine (DRAWDOWN_SCRIPT) and prints the Results summaries for a set of
// payload entries and study configurations: per zone the entry count, the 5-year adverse excursions and, per
// horizon, the browser's cells (entries, mean annualized return, mean total return, win rate), plus the Any week row.
// Input on stdin: {"source": DRAWDOWN_SCRIPT, "data": {ticker: entry}, "configs": [["WF", 0, "open"], ...]}.
// Used by profitability/diagnostics.py.
const fs = require("node:fs");
const vm = require("node:vm");

const { source, data, configs, cagrYears } = JSON.parse(fs.readFileSync(0, "utf8"));
const window = { DD_DATA: data, DD_TEST: true, addEventListener() {} };
const document = { addEventListener() {} };
vm.runInNewContext(source, { window, document });
const dd = window.DD_TEST;
const cell = c => (c ? { n: c.n, ann: c.ann, end: c.end, win: c.win } : null);
const out = {};
for (const ticker of Object.keys(data)) {
  dd.setAsset(ticker);
  out[ticker] = {};
  if (cagrYears?.length) {
    const last = dd.N - 1;
    out[ticker].windows = Object.fromEntries(cagrYears.map(y => {
      const v = dd.makeView(y);
      return [y, v && { annual: v.rawCagr, display: v.st.cagr, from: dd.iso(v.i0), to: dd.iso(last),
        carried: dd.A.obs?.[v.i0] === "0" || dd.A.obs?.[last] === "0" }];
    }));
  }
  for (const [meth, win, ex] of configs) {
    const s = dd.study(meth, win, ex, false);
    const key = meth + "|" + win + "|" + ex;
    if (!s) { out[ticker][key] = null; continue; }
    const zones = {};
    for (const z of dd.ER_Z) {
      const q = s.zones[z];
      const signals = s.ents.filter(e => e.z === z);
      zones[z] = { total: q.total, filled: q.execution.filled, freq: q.freq, missing: q.missing,
        onlySignal: signals.length === 1 ? dd.iso(signals[0].g) : null,
        downAvg: q.downAvg, downWorst: q.downWorst,
        cells: Object.fromEntries(dd.ER_H.map(([y]) => {
          const c = cell(q.cells[y]);
          if (c) {
            const returns = signals.filter(e => e.h[y]).map(e => e.h[y].ann).sort((a,b) => a-b);
            returns.pop();
            c.withoutBest = returns.length ? returns.reduce((a,b) => a+b, 0) / returns.length : null;
          }
          return [y, c];
        })) };
    }
    out[ticker][key] = { start: s.start, end: s.end, years: s.years, s0: s.s0, zones,
      bench: Object.fromEntries(dd.ER_H.map(([y]) => [y, cell(s.bench[y])])) };
  }
}
process.stdout.write(JSON.stringify(out));
