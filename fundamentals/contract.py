"""Shared data-only checks for the Fundamentals producer and dashboard reader."""
import json
from datetime import date


def validate_export(data: dict) -> set[str]:
    """Check the read-side contract before exposing any part of the file to the renderer."""
    def check(condition, field):
        if not condition:
            raise ValueError(f"invalid Fundamentals field: {field}")

    def number(x, lo, hi):
        return type(x) in (int, float) and lo <= x <= hi

    def star(x):
        return type(x) is int and 1 <= x <= 5

    def objects(xs):
        return isinstance(xs, list) and all(isinstance(x, dict) for x in xs)

    def strings(xs):
        return isinstance(xs, list) and all(isinstance(x, str) for x in xs)

    def point_pair(xs, nullable=False, legacy=False):
        if not isinstance(xs, list) or len(xs) != 2:
            return False
        a, b = xs
        if nullable and a is None:
            return b is None or number(b, 0, 100)
        return number(a, 0, 100) and number(b, 0, 100) and (legacy or a <= b)

    check(isinstance(data, dict), "root")
    check(type(data.get("schema")) is int and data["schema"] == 1, "schema")
    check(data.get("feature") == "fundamentals", "feature")
    check(data.get("methodology_version") in ("1.2", "1.2.1", "1.2.2", "1.2.3"), "methodology_version")
    check(isinstance(data.get("companies"), dict) and data["companies"], "companies")
    check(isinstance(data.get("sources", {}), dict), "sources")
    meta = data.get("indicator_meta", {})
    check(isinstance(meta, dict) and all(isinstance(v, dict) for v in meta.values()), "indicator_meta")
    reversed_legacy = set()
    for tk, c in data["companies"].items():
        check(isinstance(c, dict), tk)
        status = c.get("status")
        check(status in ("determined", "limited", "indeterminate", "not_company", "na"), f"{tk}.status")
        check(c.get("lookthrough") is None or isinstance(c["lookthrough"], str), f"{tk}.lookthrough")
        for k in ("ttm", "t4b", "capital", "net_capital", "carried_forward"):
            check(c.get(k) is None or isinstance(c[k], dict), f"{tk}.{k}")
        gate = c.get("t4b")
        if gate is not None:
            check(all(k in gate and (gate[k] is None or type(gate[k]) in (int, float))
                      for k in ("funds", "cfo", "capex", "cumulative_fcf")), f"{tk}.t4b.flows")
            w = gate.get("cash_runway")
            check("cash_runway" in gate and (w in (None, "inf") or number(w, 0, float("inf"))), f"{tk}.t4b.cash_runway")
            check(gate.get("alert") in (None, "funding", "insufficient_data"), f"{tk}.t4b.alert")
        if status in ("not_company", "na"):
            check(c.get("rating") is None and c.get("rating_max") is None, f"{tk}.rating")
            continue
        lo, hi = c.get("rating"), c.get("rating_max")
        check(star(lo) and star(hi) and lo <= hi, f"{tk}.rating/rating_max")
        check((lo == hi) == (status == "determined"), f"{tk}.status/rating")
        check(point_pair(c.get("score")), f"{tk}.score")
        check(c.get("coverage") is None or number(c["coverage"], 0, 1), f"{tk}.coverage")
        check(c.get("confidence") is None or isinstance(c["confidence"], str), f"{tk}.confidence")
        check(c.get("holding_cap") is None or star(c["holding_cap"]), f"{tk}.holding_cap")
        for k in ("confidence_reasons", "caps"):
            check(strings(c.get(k, [])), f"{tk}.{k}")
        for k in ("limiters", "notes", "dimensions", "indicators"):
            check(objects(c.get(k, [])), f"{tk}.{k}")
        for k in ("stale", "short_history"):
            check(c.get(k) is None or isinstance(c[k], bool), f"{tk}.{k}")
        if c.get("ttm"):
            ttm = c["ttm"]
            check(all(isinstance(ttm.get(k), bool) for k in ("required", "available")), f"{tk}.ttm")
            if ttm.get("q_end") is not None:
                check(isinstance(ttm["q_end"], str), f"{tk}.ttm.q_end")
                date.fromisoformat(ttm["q_end"])
        for lim in c.get("limiters", []):
            check(isinstance(lim.get("reason"), str) and
                  (lim.get("level") is None or star(lim["level"])), f"{tk}.limiters")
        carry = c.get("carried_forward") or {}
        version = carry.get("methodology_version") or c.get("methodology_version") or data["methodology_version"]
        # The historical file contains a reversed interval. Keep v1.2 readable, explicitly
        # disclose invalid endpoints, and never rearrange them or accept new ones in v1.2.1.
        legacy = version == "1.2"
        if version == "1.2.3":
            check(not any(l.get("code") == "T4b" for l in c.get("limiters", [])), f"{tk}.retired T4b cap")
        for d in c.get("dimensions", []):
            check(point_pair([d.get("inf"), d.get("sup")], legacy=legacy), f"{tk}.dimensions")
            if d["inf"] > d["sup"]:
                reversed_legacy.add(tk)
        for i in c.get("indicators", []):
            field = f"{tk}.indicators.{i.get('key', '?')}"
            check(isinstance(i.get("key"), str) and isinstance(i.get("dim"), str), field)
            check(point_pair(i.get("pts"), nullable=True, legacy=legacy), field + ".pts")
            if i["pts"][0] is not None and i["pts"][0] > i["pts"][1]:
                reversed_legacy.add(tk)
            check(strings(i.get("tags", [])), field + ".tags")
            check(objects(i.get("provenance", [])), field + ".provenance")
            value = i.get("value")
            vs = value.values() if isinstance(value, dict) else (value,)
            check(all(v is None or type(v) in (int, float) or v in ("inf", "-inf", "inapplicable") for v in vs),
                  field + ".value")
    # json.loads also accepts NaN/Infinity, and huge JSON exponents can overflow to infinity.
    json.dumps(data, allow_nan=False)
    return reversed_legacy
