"""Parity between the Python Walk-Forward mirror and the dashboard's JavaScript engine (needs node).

``compare(data)`` runs ``DRAWDOWN_SCRIPT`` in node on the payload entries and compares, for every entry of the
Historical Walk-Forward study with Close Below execution: signal week, zone, line, fill status, fill price, fill type
and the 1/3/5-year total returns. Returns a list of mismatches (empty when identical).
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from .series import weekly
from .walkforward import study_entries

HORIZONS = (52, 156, 260)


def node_available() -> bool:
    return shutil.which("node") is not None


def js_entries(data: dict) -> dict:
    from generate_dashboard import DRAWDOWN_SCRIPT

    script = Path(__file__).with_name("parity.cjs").read_text(encoding="utf-8")
    bundle = json.dumps({"source": DRAWDOWN_SCRIPT, "data": data}, allow_nan=False)
    run = subprocess.run(["node", "-e", script], input=bundle, encoding="utf-8", capture_output=True,
                         timeout=900, check=True)
    return json.loads(run.stdout)


def py_entries(key: str, entry: dict) -> dict:
    series = weekly(key, entry)
    entries, _, s0 = study_entries(series)
    rows = []
    for e in entries:
        ends = []
        for weeks in HORIZONS:
            last = e.i + weeks
            ok = e.px is not None and last < series.n and bool(series.obs[last])
            ends.append((series.p[last] / e.px - 1) * 100 if ok else None)
        rows.append([e.i, e.z, e.line, e.status, e.px, e.type, *ends])
    return {"s0": s0, "entries": rows}


def compare(data: dict, tolerance: float = 1e-9) -> list:
    expected = js_entries(data)
    problems = []
    for key, entry in data.items():
        js, py = expected.get(key), py_entries(key, entry)
        if js is None:
            problems.append(f"{key}: the browser study returned nothing")
            continue
        if js["s0"] != py["s0"]:
            problems.append(f"{key}: first signal week {py['s0']} vs browser {js['s0']}")
        if len(js["entries"]) != len(py["entries"]):
            problems.append(f"{key}: {len(py['entries'])} entries vs browser {len(js['entries'])}")
            continue
        for a, b in zip(py["entries"], js["entries"]):
            if a[:4] != b[:4] or a[5] != b[5]:
                problems.append(f"{key}: entry {a[:6]} vs browser {b[:6]}")
                break
            numbers = [(a[4], b[4])] + list(zip(a[6:], b[6:]))
            if any((x is None) != (y is None) or (x is not None and abs(x - y) > tolerance * max(1, abs(y)))
                   for x, y in numbers):
                problems.append(f"{key}: prices or returns differ at week {a[0]} ({a[1]}): {a[4:]} vs {b[4:]}")
                break
    return problems
