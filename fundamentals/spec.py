"""Active methodology spec and the v1.1 attribution ladder (plan section 10).

L1: v1.0 spec on pipeline 1.1 (no v1.1 feature)
L2: + TTM
L3: + three evidence states and provable bounds
L4: + harmonization H1-H3 and the effective-cash liquidity gate
L5: + rental / homebuilder models = v1.1 (v1.1.1: methodology_v1_1_1.json, corrective release)
"""
from __future__ import annotations

import copy
import re
from contextlib import contextmanager
from statistics import median
from typing import Dict, List, Optional

from .config import load_spec

LADDER = ("L1", "L2", "L3", "L4", "L5")
L5_VERSION = "1.1.1"        # v1.1.2 coverage release: set to "1.1.2" by its runner (draft, not frozen)


def get(name: str) -> dict:
    """Ladder specs. v1.1.1: L5 is methodology_v1_1_1.json (v1.1 parameters, corrective features); L2-L4 derive
    from it with the v1.1 features switched off as before. 'v1.1' returns the frozen v1.1 spec (reference only:
    run on the v1.1.1 pipeline it is not the archived v1.1)."""
    if name in ("v1.0", "L1"):
        return load_spec("methodology_v1.json")
    if name == "v1.1":
        return load_spec("methodology_v1_1.json")
    v111 = load_spec("methodology_v1_1_1.json")
    if name == "v1.1.2" or (name == "L5" and L5_VERSION == "1.1.2"):
        return load_spec("methodology_v1_1_2.json")
    if name == "v1.2" or (name == "L5" and L5_VERSION == "1.2"):
        return load_spec("methodology_v1_2.json")
    if name in ("v1.1.1", "L5"):
        return v111
    s = copy.deepcopy(v111)
    feats = {"ttm": True, "three_state": False, "provable_bounds": False, "harmonization": [],
             "sector_models": False, "liquidity_trap": False, "confidence_v111": False}
    if name in ("L3", "L4"):
        feats.update({"three_state": True, "provable_bounds": True, "confidence_v111": True})
    if name == "L4":
        feats.update({"harmonization": ["H1", "H2", "H3"], "liquidity_trap": True})
    s["features"] = feats
    s["version"] = f"1.1.1-{name}"
    return s


def activate(spec: dict) -> None:
    from . import metrics, scoring
    metrics.M = spec
    metrics.G = spec["general"]
    metrics.LAMBDA = spec["general"]["lambda_operating_assets"]
    scoring.M = spec
    scoring.G = spec["general"]
    scoring.GC = spec["gates_common"]
    scoring.RC = spec["requirements_common"]


@contextmanager
def using(spec: dict):
    from . import metrics
    prev = metrics.M
    activate(spec)
    try:
        yield spec
    finally:
        activate(prev)


def feature(spec: dict, name: str) -> bool:
    f = spec.get("features") or {}
    if name in ("H1", "H2", "H3"):
        return name in (f.get("harmonization") or [])
    return bool(f.get(name))


CONSTR_RE = re.compile(r"Const(ru[çc][ãa]o|\.)\s*Civil", re.I)


def sector_model(base_model: str, recs: List[dict], spec: dict, cvm_sector: str = "", sic: int = 0,
                 share_min: Optional[float] = None) -> str:
    """Mechanical rental / homebuilder assignment (v1.1 plan 4.2-4.3); only from the General model."""
    if base_model != "general" or not feature(spec, "sector_models") or not recs:
        return base_model
    sa = spec.get("sector_assignment", {})
    tail = recs[-3:]

    def share(field):
        xs = []
        for r in tail:
            ta, x = r["v"].get("total_assets"), r["v"].get(field)
            if ta and x is not None and ta > 0:
                xs.append(x / ta)
        return median(xs) if xs else 0.0

    if recs[-1]["source"] == "SEC":
        if sic in sa.get("rental", {}).get("sic", []):
            return "rental"
        if sic in sa.get("homebuilder", {}).get("sic", []):
            return "homebuilder"
        return base_model
    smin_r = share_min if share_min is not None else sa.get("rental", {}).get("share_min", 0.30)
    smin_h = share_min if share_min is not None else sa.get("homebuilder", {}).get("share_min", 0.30)
    fleet = any((r["v"].get("fleet_purchases") or 0.0) < 0 for r in recs[-1:])
    if fleet and share("ppe_net") >= smin_r:
        return "rental"
    if CONSTR_RE.search(cvm_sector or "") and share("re_inventory") >= smin_h:
        return "homebuilder"
    return base_model
