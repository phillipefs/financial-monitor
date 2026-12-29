// Runs the dashboard's own Drawdown Map engine (DRAWDOWN_SCRIPT) on a set of payload entries and prints the
// Walk-Forward Historical entries with Close Below execution: study("WF", 0, "open", false).
// Input on stdin: {"source": DRAWDOWN_SCRIPT, "data": {ticker: entry}}. Used by profitability/parity.py.
const fs = require("node:fs");
const vm = require("node:vm");

const { source, data } = JSON.parse(fs.readFileSync(0, "utf8"));
const window = { DD_DATA: data, DD_TEST: true, addEventListener() {} };
const document = { addEventListener() {} };
vm.runInNewContext(source, { window, document });
const dd = window.DD_TEST;
const out = {};
for (const ticker of Object.keys(data)) {
  dd.setAsset(ticker);
  const study = dd.study("WF", 0, "open", false);
  if (!study) { out[ticker] = null; continue; }
  out[ticker] = {
    s0: study.s0,
    entries: study.ents.map(e => [e.g, e.z, e.line, e.status, e.px ?? null, e.type ?? null,
      ...dd.ER_H.map(([y]) => e.h[y] ? e.h[y].end : null)]),
  };
}
process.stdout.write(JSON.stringify(out));
