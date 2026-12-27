const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const { groups, source } = JSON.parse(fs.readFileSync(0, "utf8"));
const checks = [];
for (const [scenario, data] of Object.entries(groups)) {
  const window = { DD_DATA: data, DD_TEST: true, addEventListener() {} };
  const document = { addEventListener() {} };
  vm.runInNewContext(source, { window, document });
  const dd = window.DD_TEST;
  for (const [ticker, asset] of Object.entries(data)) {
    dd.setAsset(ticker);
    assert.equal(asset.p.length, asset.obs.length, ticker);
    assert.equal(asset.p.length, asset.o.length, ticker);
    assert.equal(asset.p.length, asset.ot.length, ticker);
    assert.ok(asset.nc <= asset.p.length, ticker);
    assert.ok(asset.p.every(p => Number.isFinite(p) && p > 0), ticker);
    for (const [years] of dd.WINDOWS) {
      const view = dd.makeView(years);
      if (!view) continue;
      let peak = 0;
      const path = view.p.map(price => (price / (peak = Math.max(price, peak)) - 1) * 100);
      const duration = (view.p.length - 1) * 7 / 365.25;
      const cagr = (Math.pow(view.p.at(-1) / view.p[0], 1 / duration) - 1) * 100;
      const label = `${scenario} ${ticker} ${years}`;
      assert.ok(Math.abs(view.st.cd - path.at(-1)) < 0.3, label);
      assert.ok(Math.abs(view.st.md - Math.min(...path)) < 0.3, label);
      assert.ok(Math.abs(view.st.cagr - cagr) < 0.3, label);
      assert.ok(view.st.p95 <= view.st.p90 && view.st.p90 <= view.st.p75, label);
      for (const method of ["IS", "WF"]) {
        for (const execution of ["open", "line"]) {
          const result = dd.study(method, years, execution, false);
          const chart = dd.study(method, years, execution, true);
          for (const entry of result.ents) {
            assert.equal(asset.obs[entry.g], "1", label);
            assert.ok(entry.g < asset.nc, label);
            // Walk-forward uses past lines, so the chart and closed-week study agree.
            if (method === "WF") {
              assert.ok(chart.ents.some(point => point.g === entry.g && point.z === entry.z &&
                point.line === entry.line), label);
            }
            if (execution === "open" && entry.status === "filled") {
              assert.equal(entry.xi, entry.i + 1, label);
              assert.equal(result.obs[entry.xi], true, label);
              assert.equal(entry.px, asset.o[entry.g + 1] ?? asset.p[entry.g + 1], label);
            }
            for (const [year, weeks] of dd.ER_H) {
              const last = entry.g + weeks;
              const expected = entry.px != null && last < asset.nc && asset.obs[last] === "1";
              const outcome = entry.h[year];
              assert.equal(Boolean(outcome), expected, label);
              if (outcome) {
                const annual = (Math.pow(asset.p[last] / entry.px, 1 / year) - 1) * 100;
                assert.ok(Math.abs(outcome.ann - annual) < 1e-8, label);
              }
            }
          }
          const zones = Object.fromEntries(Object.entries(result.zones).map(([zone, summary]) => [
            zone, { entries: summary.total, filled: summary.execution.filled,
              completed: [1, 3, 5].map(year => summary.cells[year]?.n ?? 0),
              annualized: [1, 3, 5].map(year => summary.cells[year]?.ann ?? null) },
          ]));
          checks.push({ scenario, ticker, years, method, execution, zones });
        }
      }
    }
  }
}
console.log(JSON.stringify(checks));
