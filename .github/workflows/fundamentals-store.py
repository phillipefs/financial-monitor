"""Internal to the monthly workflow: seal accepted raw inputs; restore only a matching producer's artifact."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from zipfile import BadZipFile, ZipFile


CACHE = Path(".cache/fundamentals")
RAW = CACHE / "raw"
STAGE = CACHE / "publish-store"
RECEIPT = "store-receipt.json"
WORKFLOW = "update-dashboard-with-fundamentals.yml"
BINDINGS = ("fundamentals.json", "fundamentals/cpi_monthly.json", "finance_stocks.py", "fundamentals/overrides.json")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def api(route):
    return json.loads(subprocess.check_output(["gh", "api", route]))


def identity(run, attempt, head):
    return dict(schema=2, repository_id=os.environ["GITHUB_REPOSITORY_ID"], branch=os.environ["GITHUB_REF_NAME"],
                run_id=str(run), attempt=str(attempt), head_sha=head)


def name(run, attempt):
    return f"fundamentals-sources-v2-{run}-{attempt}"


def inventory(man):
    """Require the entire filtered store used by the build, not just a receipt alongside arbitrary files."""
    refreshed = datetime.fromisoformat(man["_refreshed_at"])
    year = refreshed.year
    q = man["_pre_quarters"]
    require(q and q[0] == "2009q2" and all(re.fullmatch(r"\d{4}q[1-4]", s) for s in q), "invalid FSDS history")
    ix = [int(s[:4]) * 4 + int(s[-1]) for s in q]
    require(ix == list(range(ix[0], ix[-1] + 1)), "gap in FSDS history")
    require(year * 4 + (refreshed.month - 1) // 3 + 1 - ix[-1] in (1, 2), "truncated or future FSDS history")
    ciks = man["_fsds_ciks"]
    require(ciks and all(type(c) is int and c > 0 for c in ciks) and ciks == sorted(set(ciks)), "invalid CIK universe")
    require(man["_sec_company_documents"]["registrants"] == len(ciks), "inconsistent SEC universe")
    paths = {"sources_manifest.json", "sec/company_tickers.json", "cvm/cad/cad_cia_aberta.csv"}
    keys = {"sec/company_tickers.json", "cvm/cad"}
    for s in q:
        k = f"sec/fsds/{s}"
        require(re.fullmatch(r"[0-9a-f]{64}", man[k].get("upstream_sha256", "")), f"unverified upstream quarter: {s}")
        keys.add(k)
        paths.add(f"sec/fsds/{s}.zip")
    absent = set(man["_cvm_absent"])
    expected = set()
    for family, first in (("dfp", 2010), ("itr", 2011), ("fca", 2010)):
        family_keys = {f"cvm/{family}/{y}" for y in range(first, year + 1)}
        expected.update(family_keys)
        require(family_keys - absent, f"empty CVM {family} family")
        for k in family_keys - absent:
            keys.add(k)
            paths.add(f"cvm/{family}/{family}_cia_aberta_{k[-4:]}.zip")
    require(absent <= expected, "unexpected CVM absence")
    require(keys == {k for k in man if not k.startswith("_")}, "incomplete or inconsistent sources manifest")
    return paths


def bindings(commit):
    return {f: git("rev-parse", f"{commit}:{f}") for f in BINDINGS}


def seal():
    rep = json.loads((CACHE / "out/fundamentals_refresh_report.json").read_text(encoding="utf-8"))
    require(rep.get("ok") is True and rep.get("dry_run") is False, "candidate build not accepted")
    candidate = json.loads((CACHE / "out/fundamentals_candidate.json").read_text(encoding="utf-8"))
    require(candidate == json.loads(Path("fundamentals.json").read_text(encoding="utf-8")), "accepted candidate not installed")
    require(subprocess.run(["git", "diff", "--quiet", "HEAD", "--", *BINDINGS]).returncode == 0,
            "accepted inputs differ from the prepared commit")
    man = json.loads((RAW / "sources_manifest.json").read_text(encoding="utf-8"))
    files = inventory(man)
    # These volatile inputs are identified, NOT backed up in this cache.
    docs = {p: sha(RAW / "sec" / p) for p in ("companyfacts.zip", "submissions.zip")}
    regulatory = {p.name: sha(p) for p in (CACHE / "work").glob("ifdata*.json")}
    receipt = identity(os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"], os.environ["GITHUB_SHA"])
    receipt.update(accepted_commit=git("rev-parse", "HEAD"), bindings=bindings("HEAD"), sec_documents=docs,
                   ifdata=regulatory, files={})
    STAGE.mkdir()                                         # fresh stage; no stale files in upload
    for f in sorted(files):
        src, dst = RAW / f, STAGE / f
        require(src.is_file() and src.stat().st_size > 0, f"missing or empty store member: {f}")
        if src.suffix == ".zip":
            with ZipFile(src) as z:
                require(z.namelist() and z.testzip() is None, f"invalid archived source: {f}")
                if f.startswith("sec/fsds/"):
                    require(set(z.namelist()) == {"sub.txt", "pre.txt", "num.txt"}, f"incomplete FSDS quarter: {f}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.link(src, dst)
        receipt["files"][f] = sha(src)
    (STAGE / RECEIPT).write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")


def unpack(archive, digest, origin, target):
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", digest or "") and "sha256:" + sha(archive) == digest,
            "artifact digest missing or mismatched")
    with ZipFile(archive) as z:
        receipt = json.loads(z.read(RECEIPT))
        require(all(receipt[k] == v for k, v in origin.items()), "wrong producer in receipt")
        accepted = receipt["accepted_commit"]
        require(re.fullmatch(r"[0-9a-f]{40}", accepted), "invalid accepted commit")
        require(subprocess.run(["git", "merge-base", "--is-ancestor", origin["head_sha"], accepted]).returncode == 0 and
                subprocess.run(["git", "merge-base", "--is-ancestor", accepted, "HEAD"]).returncode == 0,
                "accepted commit outside this branch history")
        require(receipt["bindings"] == bindings(accepted) == bindings("HEAD"), "different publication or universe")
        files = inventory(json.loads(z.read("sources_manifest.json")))
        names = [i.filename for i in z.infolist() if not i.is_dir()]
        require(set(receipt["files"]) == files and set(names) == files | {RECEIPT} and len(names) == len(files) + 1,
                "partial, duplicate or extra artifact members")
        for f in sorted(files):                          # only paths derived from checked inventory; no extractall
            dst = target / f
            dst.parent.mkdir(parents=True, exist_ok=True)
            with z.open(f) as src, dst.open("xb") as out:
                shutil.copyfileobj(src, out)
            require(dst.stat().st_size and sha(dst) == receipt["files"][f], f"invalid store member: {f}")


def restore():
    repo = os.environ["GITHUB_REPOSITORY"]
    branch = os.environ["GITHUB_REF_NAME"]
    rid = os.environ["GITHUB_REPOSITORY_ID"]
    current = int(os.environ["GITHUB_RUN_NUMBER"])
    base = f"repos/{repo}/actions"
    scratch = CACHE / "restore-store"
    CACHE.mkdir(parents=True, exist_ok=True)
    require(not RAW.exists() or (RAW.is_dir() and not any(RAW.iterdir())), "restore requires a clean raw directory")
    scratch.mkdir()
    try:
        query = urlencode(dict(branch=branch, status="completed", per_page=30))
        runs = api(f"{base}/workflows/{WORKFLOW}/runs?{query}")["workflow_runs"]
        for r in runs:
            run, attempt = r["id"], r["run_attempt"]
            if (r["run_number"] >= current or r["head_branch"] != branch or str(r["head_repository"]["id"]) != rid or
                    r["path"] != f".github/workflows/{WORKFLOW}" or r["event"] not in ("schedule", "workflow_dispatch") or
                    r["status"] != "completed" or r["conclusion"] not in ("success", "failure")):
                continue
            # Re-running only Pages does not upload a store. Validate against the
            # attempt that produced it, not the run's latest deployment attempt.
            for attempt in range(int(r["run_attempt"]), 0, -1):
                artifact = name(run, attempt)
                artifacts = api(f"{base}/runs/{run}/artifacts?name={artifact}")["artifacts"]
                if artifacts:
                    break
            else:
                continue
            items = [a for a in artifacts if a["name"] == artifact and a["expired"] is False and
                     datetime.fromisoformat(a["expires_at"]) > datetime.now(timezone.utc) and
                     datetime.fromisoformat(a["created_at"]) >= datetime.now(timezone.utc) - timedelta(days=90)]
            if len(items) != 1:
                continue
            origin = items[0].get("workflow_run")
            if origin and (origin.get("id") != run or str(origin.get("head_repository_id")) != rid or
                           origin.get("head_branch") != branch or origin.get("head_sha") != r["head_sha"]):
                continue
            jobs = api(f"{base}/runs/{run}/attempts/{attempt}/jobs?per_page=100")["jobs"]
            if not any(j["name"] == "refresh-fundamentals" and j["status"] == "completed" and
                       j["conclusion"] == "success" and any(s["name"] == "Save verified source store" and
                       s["conclusion"] == "success" for s in j["steps"]) for j in jobs):
                continue
            a = items[0]
            target = scratch / "raw"
            try:
                with (scratch / "store.zip").open("wb") as out:
                    subprocess.run(["gh", "api", f"{base}/artifacts/{a['id']}/zip"], stdout=out, check=True)
                unpack(scratch / "store.zip", a.get("digest"), identity(run, attempt, r["head_sha"]), target)
                if RAW.exists():
                    RAW.rmdir()
                target.replace(RAW)
                print(f"Verified {artifact}, artifact {a['id']}, digest {a['digest']}")
                return
            except (KeyError, ValueError, OSError, RuntimeError, subprocess.SubprocessError, BadZipFile) as exc:
                print(f"Ignoring unusable store from run {run}: {exc}", file=sys.stderr)
                shutil.rmtree(target, ignore_errors=True)
                break                                    # do not roll back through older stores; rebuild cleanly
    finally:
        shutil.rmtree(scratch)
    print("No eligible source store; rebuilding from the public sources.")


if __name__ == "__main__":
    if sys.argv[1:] == ["seal"]:
        seal()
    elif sys.argv[1:] == ["restore"]:
        restore()
    else:
        raise SystemExit("expected seal or restore")
