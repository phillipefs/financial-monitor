"""Operational methodology: the v1.2 base plus the approved production revisions."""
from __future__ import annotations

import copy
import re
from contextlib import contextmanager
from statistics import median
from . import __version__
from .config import load_spec

REVISION_FILE = "methodology_revisions.json"
REVISIONS = load_spec(REVISION_FILE)["revisions"]


def get(name: str = "L5") -> dict:
    target = __version__ if name == "L5" else name.removeprefix("v")
    if target in REVISIONS:
        corrected = copy.deepcopy(load_spec(load_spec(REVISION_FILE)["base"]))
        for version, change in REVISIONS.items():
            corrected.update(version=version, description=change["description"])
            corrected["features"].update(change.get("features", {}))
            if "broker_capital_basis" in change:
                corrected["v1_2"]["P5_broker"]["net_capital_coverage"] = change["broker_capital_basis"]
            if version == target:
                return corrected
    if target == "1.2":
        return load_spec(load_spec(REVISION_FILE)["base"])
    raise ValueError(f"Unsupported production methodology {name!r}; use its historical Git tag for research")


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
