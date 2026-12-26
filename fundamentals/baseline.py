"""Permanent baselines, freeze manifests and the test-window seal (v1.1 plan section 10-11).

Three independent copies of a baseline share one ``MANIFEST.sha256``:
1. git commit + annotated tag of the package code (working branch);
2. a local orphan branch holding only the artifacts (outputs, backtests,
   regulator caches, manifest), built with git plumbing so the working tree
   is never touched;
3. a folder outside the project with the code, artifacts and raw inputs.
``.cache/fundamentals/baseline/<version>/`` is a working copy. Nothing is pushed.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .config import CACHE_DIR, OUT_DIR, PKG_DIR, RAW_DIR, REPO_DIR, WORK_DIR

EXTERNAL_ROOT = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Documents" / "financial-monitor-baselines"
BASELINE_DIR = CACHE_DIR / "baseline"
FREEZE_DIR = PKG_DIR / "freeze"
SEALED_FROM_YEAR = 2016          # outcome metrics with D >= 2016 need a valid freeze manifest

V10_CODE = ["__init__.py", "__main__.py", "analysis.py", "backtest.py", "build.py", "canonical.py", "config.py",
            "metrics.py", "report.py", "scoring.py", "selfcheck.py", "sources_cvm.py", "sources_macro.py",
            "sources_reg.py", "sources_sec.py", "universe.py", "cpi_monthly.json", "methodology_v1.json",
            "overrides.json"]
CO_AUTHOR = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def _git(*args: str, input_bytes: Optional[bytes] = None) -> str:
    r = subprocess.run(["git", *args], cwd=REPO_DIR, input=input_bytes, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.decode(errors='replace')}")
    return r.stdout.decode(errors="replace").strip()


# ------------------------------------------------------------------ inventory
def v10_inventory() -> Dict[str, List[Path]]:
    """Files of the v1.0 baseline, by group (paths relative to the repo)."""
    code = [PKG_DIR / n for n in V10_CODE]
    outputs = sorted(p for p in OUT_DIR.iterdir() if p.is_file())
    work = [WORK_DIR / n for n in ("bt_br.pkl", "bt_us.pkl", "analysis_inputs.pkl")]
    regcache = sorted(WORK_DIR.glob("ifdata_*.json"))
    raw = sorted(p for p in RAW_DIR.rglob("*") if p.is_file())
    return {"code": code, "outputs": outputs, "work": work, "regcache": regcache, "raw": raw}


def build_manifest(groups: Dict[str, List[Path]]) -> Dict[str, dict]:
    man = {}
    for g, paths in groups.items():
        for p in paths:
            rel = p.relative_to(REPO_DIR).as_posix()
            man[rel] = {"group": g, "sha256": sha256_file(p), "size": p.stat().st_size}
    return man


def manifest_text(man: Dict[str, dict]) -> str:
    return "".join(f"{v['sha256']}  {k}\n" for k, v in sorted(man.items()))


# ------------------------------------------------------------------ git plumbing
def _mktree(entries: Dict[str, object]) -> str:
    """entries: name -> blob sha (str) or nested dict. Returns tree sha."""
    lines = []
    for name in sorted(entries):
        val = entries[name]
        if isinstance(val, dict):
            lines.append(f"040000 tree {_mktree(val)}\t{name}")
        else:
            lines.append(f"100644 blob {val}\t{name}")
    return _git("mktree", input_bytes=("\n".join(lines) + "\n").encode())


def _hash_object(path: Path) -> str:
    # --no-filters: store bytes exactly (no CRLF normalization), so artifact hashes match the manifest
    return _git("hash-object", "-w", "--no-filters", str(path))


def orphan_branch(branch: str, files: Dict[str, Path], message: str) -> str:
    """Create/replace a parentless branch whose tree is ``files`` (repo path -> source)."""
    tree: Dict[str, object] = {}
    for rel, src in files.items():
        parts = rel.split("/")
        node = tree
        for d in parts[:-1]:
            node = node.setdefault(d, {})          # type: ignore[assignment]
        node[parts[-1]] = _hash_object(src)       # type: ignore[index]
    tsha = _mktree(tree)
    csha = _git("commit-tree", tsha, "-m", message)
    _git("update-ref", f"refs/heads/{branch}", csha)
    return csha


# ------------------------------------------------------------------ v1.0 archive
def archive_v10(commit: bool = True, external: bool = True) -> dict:
    groups = v10_inventory()
    missing = [str(p) for ps in groups.values() for p in ps if not p.exists()]
    if missing:
        raise FileNotFoundError(missing)
    man = build_manifest(groups)
    text = manifest_text(man)
    man_sha = hashlib.sha256(text.encode()).hexdigest()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta = {"version": "v1.0", "created_at": stamp, "manifest_sha256": man_sha,
            "files": len(man), "bytes": sum(v["size"] for v in man.values())}

    # (working copy) .cache/fundamentals/baseline/v1.0
    wc = BASELINE_DIR / "v1.0"
    wc.mkdir(parents=True, exist_ok=True)
    for g in ("code", "outputs", "work", "regcache"):
        for p in groups[g]:
            dst = wc / p.relative_to(REPO_DIR)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
    (wc / "MANIFEST.sha256").write_text(text, encoding="utf-8")
    (wc / "manifest.json").write_text(json.dumps({"meta": meta, "files": man}, indent=1), encoding="utf-8")

    out = {"meta": meta, "working_copy": str(wc)}
    if commit:
        # (1) code commit + annotated tag on the working branch
        _git("add", *[str(p.relative_to(REPO_DIR)) for p in groups["code"]])
        staged = _git("diff", "--cached", "--name-only")
        if staged:
            _git("commit", "-m", "feat(fundamentals): v1.0 PoC baseline (methodology, pipeline, validation)\n\n"
                 f"Frozen methodology fundamentals v1.0 and its PoC pipeline. Baseline manifest sha256 {man_sha}.\n\n"
                 + CO_AUTHOR)
        code_commit = _git("rev-parse", "HEAD")
        if not _tag_exists("fundamentals-v1.0-poc"):
            _git("tag", "-a", "fundamentals-v1.0-poc", code_commit, "-m",
                 f"Fundamentals v1.0 PoC baseline (code + specs). Manifest sha256 {man_sha}")
        # (2) orphan artifacts branch + tag
        files = {f"fundamentals-v1.0/{p.relative_to(REPO_DIR).as_posix()}": p
                 for g in ("outputs", "work", "regcache") for p in groups[g]}
        tmp_man = wc / "MANIFEST.sha256"
        files["fundamentals-v1.0/MANIFEST.sha256"] = tmp_man
        files["fundamentals-v1.0/manifest.json"] = wc / "manifest.json"
        art_commit = orphan_branch("baseline/fundamentals-v1.0", files,
                                   f"Fundamentals v1.0 baseline artifacts (outputs, backtests, regulator caches). "
                                   f"Code: tag fundamentals-v1.0-poc ({code_commit[:12]}). Manifest sha256 {man_sha}.\n\n{CO_AUTHOR}")
        if _tag_exists("fundamentals-v1.0-results"):
            _git("tag", "-d", "fundamentals-v1.0-results")
        if True:
            _git("tag", "-a", "fundamentals-v1.0-results", art_commit, "-m",
                 f"Fundamentals v1.0 baseline artifacts. Manifest sha256 {man_sha}")
        out.update({"code_commit": code_commit, "artifacts_commit": art_commit})
    if external:
        # (3) outside the project: zip of code+artifacts and a raw-input copy
        ext = EXTERNAL_ROOT / "fundamentals-v1.0"
        ext.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(ext / "fundamentals-v1.0-code-and-artifacts.zip", "w", zipfile.ZIP_DEFLATED) as z:
            for g in ("code", "outputs", "work", "regcache"):
                for p in groups[g]:
                    z.write(p, p.relative_to(REPO_DIR).as_posix())
        for p in groups["raw"]:
            dst = ext / p.relative_to(REPO_DIR)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists() or dst.stat().st_size != p.stat().st_size:
                shutil.copy2(p, dst)
        (ext / "MANIFEST.sha256").write_text(text, encoding="utf-8")
        (ext / "manifest.json").write_text(json.dumps({"meta": meta, "files": man}, indent=1), encoding="utf-8")
        out["external"] = str(ext)
    return out


def _tag_exists(tag: str) -> bool:
    return bool(_git("tag", "--list", tag))


def verify_v10() -> dict:
    """Recompute every hash in the three copies against the working-copy manifest."""
    wc = BASELINE_DIR / "v1.0"
    man = json.loads((wc / "manifest.json").read_text(encoding="utf-8"))["files"]
    res = {"working_copy": [], "external": [], "git_code": [], "git_artifacts": [], "live": []}
    ext = EXTERNAL_ROOT / "fundamentals-v1.0"
    zf = zipfile.ZipFile(ext / "fundamentals-v1.0-code-and-artifacts.zip") if ext.exists() else None
    for rel, v in man.items():
        g = v["group"]
        if g != "raw":
            p = wc / rel
            if not p.exists() or sha256_file(p) != v["sha256"]:
                res["working_copy"].append(rel)
            if zf is None or hashlib.sha256(zf.read(rel)).hexdigest() != v["sha256"]:
                res["external"].append(rel)
        else:
            p = ext / rel
            if not p.exists() or sha256_file(p) != v["sha256"]:
                res["external"].append(rel)
        if g == "code":
            # the code commit goes through git's line-ending normalization (core.autocrlf): the blob is
            # compared with the working-copy bytes as stored and with CRLF normalized to LF
            blob = subprocess.run(["git", "show", f"fundamentals-v1.0-poc:{rel}"], cwd=REPO_DIR, capture_output=True).stdout
            raw = (wc / rel).read_bytes() if (wc / rel).exists() else b""
            if hashlib.sha256(blob).hexdigest() not in (v["sha256"], hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()):
                res["git_code"].append(rel)
        elif g != "raw":
            blob = subprocess.run(["git", "show", f"fundamentals-v1.0-results:fundamentals-v1.0/{rel}"], cwd=REPO_DIR,
                                  capture_output=True).stdout
            if hashlib.sha256(blob).hexdigest() != v["sha256"]:
                res["git_artifacts"].append(rel)
    return {"files": len(man), "mismatches": {k: v for k, v in res.items() if v},
            "ok": not any(res[k] for k in ("working_copy", "external", "git_code", "git_artifacts"))}


# ------------------------------------------------------------------ freeze & seal
def freeze_manifest_path(version: str = "v1.1") -> Path:
    return FREEZE_DIR / f"freeze_{version}.json"


def is_unsealed(version: str = "v1.1") -> bool:
    p = freeze_manifest_path(version)
    if not p.exists():
        return False
    m = json.loads(p.read_text(encoding="utf-8"))
    return bool(m.get("code_sha256")) and bool(m.get("spec_sha256")) and bool(m.get("criteria"))


def assert_unsealed(years: Iterable[int], version: str = "v1.1") -> None:
    """Refuse outcome metrics on sealed evaluation years unless the freeze manifest exists."""
    ys = [int(y) for y in years]
    if any(y >= SEALED_FROM_YEAR for y in ys) and not is_unsealed(version):
        raise PermissionError(f"Sealed: outcome metrics with D >= {SEALED_FROM_YEAR} need the {version} freeze manifest "
                              f"({freeze_manifest_path(version)}).")


def code_hash(files: Optional[List[str]] = None) -> str:
    names = files or sorted(p.name for p in PKG_DIR.iterdir() if p.suffix in (".py", ".json") and p.is_file())
    h = hashlib.sha256()
    for n in names:
        h.update(n.encode())
        h.update(sha256_file(PKG_DIR / n).encode())
    return h.hexdigest()


def freeze_v11(criteria: dict, calibration_summary: dict, commit: bool = True) -> dict:
    """Freeze v1.1 before unsealing: spec date + criteria written into the spec, manifest with hashes,
    local commit of fundamentals/ and tag 'fundamentals-v1.1' (no push)."""
    spec_path = PKG_DIR / "methodology_v1_1.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    spec["frozen_on"] = stamp[:10]
    spec["validation_v11"]["criteria"] = criteria
    spec_path.write_text(json.dumps(spec, indent=1, ensure_ascii=False), encoding="utf-8")
    FREEZE_DIR.mkdir(parents=True, exist_ok=True)
    manifest = {"version": "v1.1", "frozen_at": stamp, "spec_sha256": sha256_file(spec_path),
                "code_sha256": code_hash(), "criteria": criteria, "calibration_summary": calibration_summary,
                "baseline_v1_0_manifest": json.loads((BASELINE_DIR / "v1.0" / "manifest.json").read_text(encoding="utf-8"))["meta"]["manifest_sha256"]}
    path = freeze_manifest_path("v1.1")
    path.write_text(json.dumps(manifest, indent=1, default=str), encoding="utf-8")
    out = {"manifest": str(path), **{k: manifest[k] for k in ("frozen_at", "spec_sha256", "code_sha256")}}
    if commit:
        files = [str(p.relative_to(REPO_DIR)) for p in sorted(PKG_DIR.iterdir())
                 if p.is_file() and p.suffix in (".py", ".json")] + [str(path.relative_to(REPO_DIR))]
        _git("add", *files)
        _git("commit", "-m", "feat(fundamentals): v1.1 methodology frozen before unsealing the test window\n\n"
             f"TTM, three evidence states, provable bounds, SEC frozen representation, harmonization H1-H3, rental and "
             f"homebuilder models, capital entity consistency, event families F1-F5, pre-registered criteria.\n"
             f"spec sha256 {manifest['spec_sha256']} | code sha256 {manifest['code_sha256']}\n\n" + CO_AUTHOR)
        sha = _git("rev-parse", "HEAD")
        if not _tag_exists("fundamentals-v1.1"):
            _git("tag", "-a", "fundamentals-v1.1", sha, "-m", f"Fundamentals v1.1 frozen {stamp}. spec {manifest['spec_sha256'][:16]}")
        out["commit"] = sha
    return out
