"""Evidence report of the Profitability and Strategy scores, from a generated dashboard.

    python -m profitability.audit DASHBOARD_HTML OUTPUT_DIR [--cdi]

Rebuilds the scores from the page's DD_DATA and writes ``report.md`` and ``report.json`` to OUTPUT_DIR (keep it
outside the repository):
group sizes, score distributions, badge frequencies, the evidence tiers of the Walk-Forward badges (1.2.0) and their
sensitivity to the best episode left out, real examples, sensitivity runs (weights, windows, badge thresholds,
Strategy groups, common signal period, best episode left out), as-of rebuilds (look-ahead check and rank stability),
stability across market periods, the embedded PROF_DATA against the rebuild, and the parity of the Walk-Forward
mirror with the dashboard's JavaScript (needs node).
"""
from __future__ import annotations

import argparse
import copy
import json
import re
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import build, load_config, load_cpi
from .engine import BADGE_IDS as BADGES, ENTRY_BADGES as ENTRY, EXIT_BADGES, fixed_zone_exits, trades
from .parity import compare, node_available
from .series import truncate, weekly, window_start
from .stats import median
from .walkforward import study_entries

ZONES = ("P90", "P95")


def page_payloads(path: Path) -> tuple[dict, dict | None]:
    html = path.read_text(encoding="utf-8")
    dd = re.search(r"window\.DD_DATA=(\{.*?\});window\.SIGNAL_HISTORY=", html)
    if not dd:
        raise ValueError(f"DD_DATA not found in {path}")
    prof = re.search(r"window\.PROF_DATA=(\{.*?\});</script>", html)
    return json.loads(dd.group(1)), (json.loads(prof.group(1).replace("<\\/", "</")) if prof else None)


def meta_for(data: dict) -> dict:
    from finance_stocks import assets
    from generate_dashboard import _configured_ticker
    return {_configured_ticker(a): {"market": str(a.get("setor", "")), "sector": a.get("industria")} for a in assets}


def spearman(a: dict, b: dict) -> tuple[float | None, int]:
    keys = [k for k in a if a.get(k) is not None and b.get(k) is not None]
    if len(keys) < 3:
        return None, len(keys)
    return float(pd.Series([a[k] for k in keys]).corr(pd.Series([b[k] for k in keys]), method="spearman")), len(keys)


def scores(payload: dict, field: str = "prof") -> dict:
    return {k: a[field]["score"] for k, a in payload["assets"].items()}


def by_group(payload: dict, market: str, group: str) -> dict:
    return {k: a["prof"]["score"] for k, a in payload["assets"].items()
            if a["mk"] == market and a["prof"]["g"] == group}


def top(values: dict, n: int) -> set:
    return {k for k, _ in sorted(((k, v) for k, v in values.items() if v is not None), key=lambda x: -x[1])[:n]}


def distribution(values) -> dict:
    v = np.array([x for x in values if x is not None], dtype=float)
    if not v.size:
        return {"n": 0}
    q = np.quantile(v, [0, .1, .25, .5, .75, .9, 1])
    return {"n": int(v.size), **{k: round(float(x), 1) for k, x in zip(("min", "p10", "p25", "p50", "p75", "p90", "max"), q)}}


def badge_counts(payload: dict) -> dict:
    out = {}
    for market in payload["markets"]:
        rows = [a for a in payload["assets"].values() if a["mk"] == market]
        # eligible badges (every any-week badge is eligible); the provisional Walk-Forward badges are counted apart
        out[market] = {b: sorted(a["tk"] for a in rows if any(x["id"] == b and not x.get("prov") for x in a["badges"]))
                       for b in BADGES}
        out[market].update({f"{b} (provisional)": sorted(a["tk"] for a in rows if any(x["id"] == b and x.get("prov")
                                                                                     for x in a["badges"]))
                            for b in ENTRY})
        out[market]["_assets"] = len(rows)
        out[market]["_alerts"] = sum(len(a["alerts"]) for a in rows)
    return out


def compare_runs(base: dict, other: dict, label: str) -> dict:
    """Spearman of Profitability (per market x group) and Strategy (per market) between two builds."""
    out = {"run": label, "prof": {}, "strat": {}}
    for market in base["markets"]:
        for group in base["cfg"]["ranking_groups"]:
            a, b = by_group(base, market, group), by_group(other, market, group)
            rho, n = spearman(a, b)
            if n:
                k = max(1, round(0.1 * sum(v is not None for v in a.values())))
                overlap = len(top(a, k) & top(b, k))
                out["prof"][f"{market}/{group}"] = {"rho": None if rho is None else round(rho, 3), "n": n,
                                                    "top10pct_kept": f"{overlap}/{k}"}
        sa = {k: a["strat"]["score"] for k, a in base["assets"].items() if a["mk"] == market}
        sb = {k: a["strat"]["score"] for k, a in other["assets"].items() if a["mk"] == market}
        rho, n = spearman(sa, sb)
        out["strat"][market] = {"rho": None if rho is None else round(rho, 3), "n": n,
                                "scored": [sum(v is not None for v in sa.values()), sum(v is not None for v in sb.values())]}
    return out


def shifted(cfg: dict, path: tuple, key: str, delta: float) -> dict:
    """Move one weight by ``delta`` and rescale the others so the weights still add up to 1."""
    cfg = copy.deepcopy(cfg)
    weights = cfg
    for p in path:
        weights = weights[p]
    new = min(max(weights[key] + delta, 0.0), 1.0)
    rest = sum(v for k, v in weights.items() if k != key)
    for k in weights:
        weights[k] = new if k == key else weights[k] * (1 - new) / rest
    return cfg


def sensitivity(data: dict, meta: dict, base: dict, cfg: dict, cpi: dict) -> list:
    runs = []

    def run(label: str, c: dict):
        runs.append(compare_runs(base, build(data, meta, cpi=cpi, config=c), label))

    for pillar in cfg["profitability"]["pillars"]:
        for delta in (0.10, -0.10):
            run(f"Profitability weight {pillar} {delta:+.2f}", shifted(cfg, ("profitability", "pillars"), pillar, delta))
    for w3, w5 in ((0.5, 0.5), (0.3, 0.7)):
        c = copy.deepcopy(cfg)
        for g in ("consolidated", "established"):
            c["ranking_groups"][g]["score_horizons"] = {"3": w3, "5": w5}
        run(f"Profitability horizons 3Y/5Y = {w3}/{w5}", c)
    for pillar in cfg["strategy"]["pillars"]:
        run(f"Strategy weight {pillar} +0.10", shifted(cfg, ("strategy", "pillars"), pillar, 0.10))
    c = copy.deepcopy(cfg)
    c["strategy"]["status"]["provisional_min"] = c["strategy"]["status"]["eligible_min"]
    run("Strategy groups: Eligible only (10+ episodes)", c)
    c = copy.deepcopy(cfg)
    c["strategy"]["signal_since"] = "2007-01-01"
    run("Strategy signals since 2007-01-01 (common period)", c)
    c = copy.deepcopy(cfg)
    c["strategy"]["drop_best"] = True
    run("Strategy without each asset's best episode", c)
    return runs


def main_window_10y(data: dict, meta: dict, base: dict, cfg: dict, cpi: dict) -> dict:
    """The original proposal: one Main ranking of every 10+ year asset on a common 10-year window."""
    c = copy.deepcopy(cfg)
    for status in c["history_status"]:
        if status["id"] == "consolidated":
            status["min_years"] = 10
    c["ranking_groups"]["consolidated"]["window_years"] = 10     # every 10+ year asset on the last 10 years
    alt = build(data, meta, cpi=cpi, config=c)
    out = {}
    for market in base["markets"]:
        for group in ("consolidated", "established"):
            a = by_group(base, market, group)
            b = {k: alt["assets"][k]["prof"]["score"] for k in a}
            rho, n = spearman(a, b)
            out[f"{market}/{group}"] = {"rho_vs_10y_main": None if rho is None else round(rho, 3), "n": n}
        elite_base = {k for k, x in base["assets"].items() if x["mk"] == market and any(b["id"] == "elite" for b in x["badges"])}
        elite_alt = {k for k, x in alt["assets"].items() if x["mk"] == market and any(b["id"] == "elite" for b in x["badges"])}
        out[f"{market}/elite"] = {"split": sorted(elite_base), "main_10y": sorted(elite_alt),
                                  "common": len(elite_base & elite_alt)}
    return out


def badge_thresholds(data: dict, meta: dict, cfg: dict, cpi: dict) -> dict:
    out = {}
    for name, key, values in (("highly_consistent", "min_win_rate", (85, 95)),
                              ("highly_consistent", "min_outperformance", (50, 70)),
                              ("highly_profitable", "min_median_score", (75, 85)),
                              ("low_profitability", "max_median_score", (15, 25)),
                              ("elite", "min_percentile", (85, 95))):
        for v in values:
            c = copy.deepcopy(cfg)
            c["badges"][name][key] = v
            counts = badge_counts(build(data, meta, cpi=cpi, config=c))
            out[f"{name}.{key}={v}"] = {m: len(counts[m][name]) for m in counts}
    return out


# ---------------------------------------------------------------- Walk-Forward badges in evidence tiers (1.2.0)
def _tier_state(ev: dict) -> str:
    if "tier" not in ev:
        return "excluded"
    if ev["tier"] == "insufficient":
        return "insufficient (data)" if ev.get("data") else "insufficient"
    if ev["state"] == "na":
        return ev["tier"] + " not evaluated (data)"
    return f"{ev['tier']} {ev['state']}"


def entry_badge_tiers(payload: dict) -> dict:
    """Per market x history group x zone x badge: the zones by tier and state, and the badges granted after the
    Low/High Risk conflict rule."""
    out = {}
    for a in payload["assets"].values():
        for zone in ZONES:
            node = out.setdefault(a["mk"], {}).setdefault(a["prof"]["g"], {}).setdefault(zone, {})
            for bid in ENTRY:
                row = node.setdefault(bid, {})
                state = _tier_state(a["eval"][bid]["zones"][zone])
                row[state] = row.get(state, 0) + 1
                for b in a["badges"]:
                    if b["id"] == bid and zone in b["zones"]:
                        key = "granted provisional" if b.get("prov") else "granted eligible"
                        row[key] = row.get(key, 0) + 1
    return out


def _tier_after(asset: dict, bid: str, zone: str) -> tuple:
    """(tier, outcome) of a badge in a zone: granted at a tier, or why not."""
    ev = asset["eval"][bid]["zones"][zone]
    for b in asset["badges"]:
        if b["id"] == bid and zone in b["zones"]:
            return ("provisional" if b.get("prov") else "eligible"), "granted"
    if ev.get("tier") == "insufficient":
        return "insufficient", "under the provisional minimum"
    if ev["state"] == "fail":
        return ev["tier"], "criteria not met"
    if ev["state"] == "pass":
        return ev["tier"], "withheld by the risk conflict rule"
    return ev.get("tier"), "not evaluated (data)"


def entry_badge_sensitivity(data: dict, meta: dict, base: dict, cfg: dict, cpi: dict) -> dict:
    """Every granted Walk-Forward badge rebuilt without its best episode, and without each episode in turn.

    The best episode is the one with the highest return at the badge's own horizon, inside the badge's own set:
    5Y for Low/High Risk (episodes with the 5Y exit observed), 12 months for Fast Recovery, and for Efficient Timing,
    which needs both horizons, separately the best at 3Y and the best at 5Y of the score set. The rebuild is per asset:
    a Walk-Forward badge never depends on the other assets. Outcomes: kept at its tier, eligible to provisional,
    lost under the provisional minimum, lost on the criteria (or another reason)."""
    weeks = cfg["horizons"]
    w12 = cfg["recovery"]["weeks_12m"]
    sets = {"low_risk": ((weeks["5"],), [("5Y", weeks["5"])]), "high_risk": ((weeks["5"],), [("5Y", weeks["5"])]),
            "fast_recovery": ((w12,), [("12M", w12)]),
            **{bid: ((weeks["1"],), [("12M", weeks["1"])]) for bid in EXIT_BADGES},
            "efficient_timing": ((weeks["3"], weeks["5"]), [("3Y", weeks["3"]), ("5Y", weeks["5"])])}
    benches = [s["benchmark"] for s in cfg["universe"]["markets"].values() if s["benchmark"] in data]

    def rebuild(key: str, exclude=()) -> dict:
        c = copy.deepcopy(cfg)
        c["strategy"]["exclude_entries"] = set(exclude)
        sub = {k: data[k] for k in [key, *benches]}
        return build(sub, {k: meta[k] for k in sub if k in meta}, cpi=cpi, config=c)["assets"][key]

    def outcome(tier: str, after: tuple) -> str:
        t, why = after
        if why == "granted":
            return "kept" if t == tier else "eligible to provisional" if (tier, t) == ("eligible", "provisional") \
                else f"{tier} to {t}"
        if why == "under the provisional minimum":
            return "lost: under the provisional minimum"
        return "lost: criteria not met" if why == "criteria not met" else "lost: " + why

    grants, sanity = [], []
    for key, a in sorted(base["assets"].items()):
        mine = [(b["id"], z, "provisional" if b.get("prov") else "eligible") for b in a["badges"]
                if b["id"] in ENTRY for z in b["zones"]]
        if not mine:
            continue
        alone = rebuild(key)              # alone, the any-week badges lose their peer group; the Walk-Forward ones must not move
        walk = lambda bs: json.loads(json.dumps([x for x in bs if x["id"] in ENTRY]))
        if walk(alone["badges"]) != walk(a["badges"]) or json.loads(json.dumps(alone["alerts"])) != json.loads(json.dumps(a["alerts"])):
            sanity.append(key)
        series = weekly(key, data[key])
        entries, _lines, s0 = study_entries(series)
        n = series.n
        for bid, zone, tier in mine:
            done_at, runs = sets[bid]
            pool = [e for e in entries if e.z == zone and e.i >= s0 and e.status == "filled"
                    and all(e.i + w < n and series.obs[e.i + w] for w in done_at)]
            if bid in EXIT_BADGES:
                measured = fixed_zone_exits(series, pool, s0, cfg)["_measured"]
                pool = [e for e in pool if e.i in measured]
            row = {"asset": key, "market": a["mk"], "group": a["prof"]["g"], "zone": zone, "badge": bid, "tier": tier,
                   "episodes": a["eval"][bid]["zones"][zone].get("n"), "best": {}}
            for label, w in runs:
                best = max(pool, key=lambda e: series.p[e.i + w] / e.px)
                after = _tier_after(rebuild(key, {(key, zone, best.i)}), bid, zone)
                row["best"][label] = {"week": series.week(best.i).isoformat(), "after": list(after),
                                      "outcome": outcome(tier, after)}
            loo = [outcome(tier, _tier_after(rebuild(key, {(key, zone, e.i)}), bid, zone)) for e in pool]
            row["one_out"] = {"removals": len(loo), "still_granted": sum(not o.startswith("lost") for o in loo),
                              "outcomes": {o: loo.count(o) for o in sorted(set(loo))}}
            grants.append(row)

    summary = {}
    for r in grants:
        for label, res in r["best"].items():
            name = r["badge"] if len(r["best"]) == 1 else f"{r['badge']} (best {label} removed)"
            node = summary.setdefault(r["tier"], {}).setdefault(name, {"grants": 0, "still granted after any single removal": 0})
            node["grants"] += 1
            node[res["outcome"]] = node.get(res["outcome"], 0) + 1
            node["still granted after any single removal"] += r["one_out"]["still_granted"] == r["one_out"]["removals"]
    return {"definition": "best episode = highest return at the badge's horizon inside its own episode set; "
                          "Efficient Timing separately at 3Y and at 5Y; one_out removes each episode in turn",
            "grants": len(grants), "summary": summary,
            "lost_or_downgraded": [r for r in grants if any(v["outcome"] != "kept" for v in r["best"].values())],
            "rebuild_alone_mismatches": sanity}


def as_of_checks(data: dict, meta: dict, base: dict, cfg: dict, cpi: dict, cuts: list) -> list:
    out = []
    for cut in cuts:
        cut_day = date.fromisoformat(cut)
        cut_day -= timedelta(days=cut_day.weekday())
        old = {}
        for k, e in data.items():
            t = truncate(e, cut_day)
            if t is not None:
                old[k] = t
        mismatch = []
        for k, e in data.items():
            if e.get("grupo") not in ("Brasil", "EUA") or k not in old:
                continue
            full = [(x.i, x.z, x.line) for x in study_entries(weekly(k, e))[0]]
            prefix = [(x.i, x.z, x.line) for x in study_entries(weekly(k, old[k]))[0]]
            n = weekly(k, old[k]).n
            if prefix != [x for x in full if x[0] < n]:
                mismatch.append(k)
        then = build(old, meta, cpi=cpi, config=cfg)
        row = compare_runs(then, base, f"as of {cut_day} vs today")
        row["lookahead_mismatches"] = mismatch
        row["assets"] = len(old)
        out.append(row)
    return out


def period_stability(data: dict, meta: dict, cfg: dict) -> dict:
    """Median 5Y CAGR ranks of the 20+ year assets for entries in two halves of the 20-year window."""
    out = {}
    for market in cfg["universe"]["markets"]:
        first, second = {}, {}
        for k, e in data.items():
            if (meta.get(k, {}).get("market") or e.get("grupo")) != market or k in cfg["universe"]["excluded"]:
                continue
            s = weekly(k, e)
            if s.years() < 20:
                continue
            i0 = window_start(s, 20)
            last = s.n - 1 - 260
            mid = (i0 + last) // 2
            for store, lo, hi in ((first, i0, mid), (second, mid + 1, last)):
                idx = np.arange(lo, hi + 1)
                idx = idx[s.obs[idx] & s.obs[idx + 260]]
                store[k] = median(trades(s, idx, 260, "close").cagr) if len(idx) else None
        rho, n = spearman(first, second)
        out[market] = {"rho_first_vs_second_half": None if rho is None else round(rho, 3), "n": n}
    return out


def examples(payload: dict) -> dict:
    out = {}
    for market in payload["markets"]:
        rows = [a for a in payload["assets"].values() if a["mk"] == market]
        scored = [a for a in rows if a["prof"]["score"] is not None]
        both = [a for a in scored if a["strat"]["score"] is not None]
        pick = lambda xs, key, rev, n=5: [f"{a['tk']} ({key(a):.0f})" for a in sorted(xs, key=key, reverse=rev)[:n]]
        out[market] = {
            "top_profitability": pick([a for a in scored if a["prof"]["g"] == "consolidated"], lambda a: a["prof"]["score"], True),
            "bottom_profitability": pick([a for a in scored if a["prof"]["g"] == "consolidated"], lambda a: a["prof"]["score"], False),
            "top_strategy": pick(both, lambda a: a["strat"]["score"], True),
            "high_both": [f"{a['tk']} (P {a['prof']['score']:.0f} / S {a['strat']['score']:.0f})" for a in both
                          if a["prof"]["score"] >= 70 and a["strat"]["score"] >= 70],
            "high_profit_low_strategy": [f"{a['tk']} (P {a['prof']['score']:.0f} / S {a['strat']['score']:.0f})" for a in both
                                         if a["prof"]["score"] >= 70 and a["strat"]["score"] < 40],
            "low_profit_high_strategy": [f"{a['tk']} (P {a['prof']['score']:.0f} / S {a['strat']['score']:.0f})" for a in both
                                         if a["prof"]["score"] < 40 and a["strat"]["score"] >= 70],
        }
    return out


def counts(payload: dict) -> dict:
    out = {}
    for market, m in payload["markets"].items():
        rows = [a for a in payload["assets"].values() if a["mk"] == market]
        out[market] = {
            "assets": len(rows),
            "history": {g: sum(a["hs"] == g for a in rows) for g in payload["cfg"]["ranking_groups"]},
            "groups": m["groups"],
            "profitability_scored": sum(a["prof"]["score"] is not None for a in rows),
            "not_scored_reasons": pd.Series([(a["prof"]["why"] or "")[:70] for a in rows
                                             if a["prof"]["score"] is None]).value_counts().to_dict(),
            "strategy": {"kind": pd.Series([a["strat"]["kind"] or "none" for a in rows]).value_counts().to_dict(),
                         "status": pd.Series([a["strat"]["status"] or "insufficient" for a in rows]).value_counts().to_dict(),
                         "zone_status": {z: pd.Series([a["strat"]["z"][z]["st"] for a in rows]).value_counts().to_dict()
                                         for z in ("P90", "P95")},
                         "populations": m["strat"]},
            "distribution": {
                **{f"profitability/{g}": distribution(a["prof"]["score"] for a in rows if a["prof"]["g"] == g)
                   for g in payload["cfg"]["ranking_groups"]},
                "strategy": distribution(a["strat"]["score"] for a in rows),
                "P90": distribution(a["strat"]["z"]["P90"]["s"] for a in rows),
            },
            "no_dividend_adjustment_in_window": sorted(a["tk"] for a in rows if a.get("div") == 0),
            "data_warnings": sorted(f"{a['tk']}:{'|'.join(a['dq']['warn'])}" for a in rows if a["dq"]["warn"]),
            "critical": sorted(a["tk"] for a in rows if a["dq"]["crit"]),
        }
    return out


def embedded_check(page: dict | None, base: dict) -> dict:
    if not page:
        return {"present": False}
    diffs = []
    for k, a in base["assets"].items():
        b = page["assets"].get(k)
        if b is None:
            diffs.append(f"{k}: missing in the page")
            continue
        for field in ("prof", "strat"):
            if a[field]["score"] != b[field]["score"]:
                diffs.append(f"{k}: {field} {b[field]['score']} in the page vs {a[field]['score']} rebuilt")
        if json.loads(json.dumps(a["badges"])) != b["badges"]:
            diffs.append(f"{k}: badges differ")
        if json.loads(json.dumps(a["alerts"])) != b["alerts"]:
            diffs.append(f"{k}: alerts differ")
        if page.get("v") == base["v"] and (a["prof"]["return_rank"] != b["prof"].get("return_rank") or
                any(a["strat"]["z"][z]["exit"] != b["strat"]["z"][z].get("exit") for z in ZONES)):
            diffs.append(f"{k}: return rank or zone exits differ")
    return {"present": True, "version": page.get("v"), "differences": diffs}


def markdown(report: dict) -> str:
    lines = ["# Profitability Score — audit report", "", f"Methodology v{report['version']} · page {report['page']}", ""]

    def section(title, obj):
        lines.extend([f"## {title}", "", "```json", json.dumps(obj, indent=1, ensure_ascii=False), "```", ""])

    for key, title in (("counts", "Groups, reliability and distributions"), ("badges", "Badge frequency"),
                       ("examples", "Real examples"), ("sensitivity", "Sensitivity"),
                       ("main_window_10y", "Original proposal: one 10-year Main ranking"),
                       ("badge_thresholds", "Badge thresholds"),
                       ("entry_badge_tiers", "Walk-Forward badges by evidence tier"),
                       ("entry_badge_sensitivity", "Walk-Forward badges without their best episode"),
                       ("as_of", "As-of rebuilds (look-ahead and stability)"),
                       ("periods", "Stability across market periods"), ("embedded", "Embedded PROF_DATA vs rebuild"),
                       ("parity", "Walk-Forward mirror vs browser engine")):
        section(title, report.get(key))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("page", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cdi", action="store_true", help="fetch the CDI (otherwise it is left out)")
    args = parser.parse_args()
    data, page = page_payloads(args.page)
    meta = meta_for(data)
    cfg, cpi = load_config(), load_cpi()
    cdi = None
    if args.cdi:
        from .cdi import fetch_cdi
        cdi = fetch_cdi()
    base = build(data, meta, cdi=cdi, cpi=cpi, config=cfg)
    report = {"version": cfg["version"], "page": str(args.page), "counts": counts(base), "examples": examples(base)}
    report["badges"] = {m: {k: (len(v) if isinstance(v, list) else v) for k, v in c.items()} | {"tickers": {k: v for k, v in c.items() if isinstance(v, list)}}
                        for m, c in badge_counts(base).items()}
    print("sensitivity...")
    report["sensitivity"] = sensitivity(data, meta, base, cfg, cpi)
    report["main_window_10y"] = main_window_10y(data, meta, base, cfg, cpi)
    report["badge_thresholds"] = badge_thresholds(data, meta, cfg, cpi)
    report["entry_badge_tiers"] = entry_badge_tiers(base)
    print("entry badge sensitivity...")
    report["entry_badge_sensitivity"] = entry_badge_sensitivity(data, meta, base, cfg, cpi)
    print("as-of rebuilds...")
    report["as_of"] = as_of_checks(data, meta, base, cfg, cpi, ["2024-12-30", "2022-12-26", "2020-12-28"])
    report["periods"] = period_stability(data, meta, cfg)
    report["embedded"] = embedded_check(page, base)
    if node_available():
        print("browser parity...")
        universe = {k: v for k, v in data.items() if (meta.get(k, {}).get("market") or v.get("grupo")) in cfg["universe"]["markets"]}
        problems = compare(universe)
        report["parity"] = {"assets": len(universe), "mismatches": problems}
    else:
        report["parity"] = {"skipped": "node unavailable"}
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    (args.output / "report.md").write_text(markdown(report), encoding="utf-8")
    print(f"Report written to {args.output}")


if __name__ == "__main__":
    main()
