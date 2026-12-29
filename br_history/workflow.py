"""Steps around the review that add an asset to the reviewed Brazilian history or refresh the package.

The add-asset skill (.agents/skills/add-asset) runs them in order:

    python -m br_history.workflow yahoo OUT [TICKER ...]
    python -m br_history.workflow diff-ledger OLD_EVENTS NEW_EVENTS --until 2026-12-23
    python -m br_history.workflow promote PACKAGE PREVIEW [TICKER ...] [--decision TEXT] [--replace-existing] [--keep TICKER ...]
    python -m br_history.workflow fundamentals-seal
    python -m br_history.workflow fundamentals-check TICKER

``yahoo`` stores the daily Yahoo bars the review reads (raw and adjusted close, dividends, splits).
``diff-ledger`` lists the ledger rows a new fetch adds or removes, ignoring the retrieval date.
``promote`` copies a reviewed package into ``database/`` and registers the approved assets in
``br_history/approved.json`` and ``drawdown_anchors.json``; it refuses a package whose review
changes an asset already approved unless ``--replace-existing`` records the owner's approval.
``fundamentals-seal`` records a new model entry in ``fundamentals/overrides.json`` in the Fundamentals
runtime manifest, and ``fundamentals-check`` confirms the monthly refresh can rate the asset.
"""

import argparse
import collections
import csv
import gzip
import hashlib
import json
import shutil
import time
import zipfile
from datetime import date
from pathlib import Path

from br_history.archive import EVENT_FIELDS, digest

ROOT = Path(__file__).resolve().parent.parent


def fetch_yahoo(out, tickers, attempts=3):
    import yfinance as yf

    out.mkdir(parents=True, exist_ok=True)
    missing = []
    for ticker in tickers:
        for attempt in range(attempts):
            frame = yf.download(ticker, period="max", auto_adjust=False, actions=True, progress=False,
                                multi_level_index=False)
            if not frame.empty:
                frame.to_csv(out / f"{ticker}.csv.gz")
                break
            time.sleep(2 * (attempt + 1))
        else:
            missing.append(ticker)
    return missing


def ledger_rows(path):
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        rows = csv.reader(stream)
        if tuple(next(rows)) != EVENT_FIELDS:
            raise ValueError(f"Unexpected columns: {path}")
        keep = [index for index, name in enumerate(EVENT_FIELDS) if name != "retrieved"]
        return collections.Counter(tuple(row[i] for i in keep) for row in rows)


def diff_ledger(old_path, new_path, until=None):
    """Rows only in one ledger, by issuer root; ``archived`` counts those up to the archive's end."""
    old, new = ledger_rows(old_path), ledger_rows(new_path)
    root, last_cum = EVENT_FIELDS.index("root"), EVENT_FIELDS.index("last_cum")
    report = {}
    for change, rows in (("added", new - old), ("removed", old - new)):
        for row, count in rows.items():
            item = report.setdefault(row[root], {"added": 0, "removed": 0, "archived": 0, "rows": []})
            item[change] += count
            if until is None or row[last_cum] <= until:
                item["archived"] += count
                item["rows"].append((change, row))
    old_roots = {row[root] for row in old}
    return {name: item | {"new_issuer": name not in old_roots} for name, item in sorted(report.items())}


def write_json(path, data, indent):
    """Keep the file's indentation and line endings so a change shows as a small diff."""
    crlf = path.is_file() and b"\r\n" in path.read_bytes()
    text = json.dumps(data, indent=indent, ensure_ascii=False) + "\n"
    path.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def package_files(manifest):
    return {entry["file"]: entry["sha256"] for entry in [*manifest["files"], manifest["exdates"], manifest["events"]]}


def promote(package, preview_path, tickers, *, decision=None, replace_existing=False, keep=(),
            database=ROOT / "database", registry=ROOT / "br_history" / "approved.json",
            anchors_path=ROOT / "drawdown_anchors.json", today=None):
    """``keep`` holds approved assets whose current rule stays although the review proposes another."""
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = package_files(manifest)
    for name, sha256 in files.items():
        if digest(package / name) != sha256:
            raise ValueError(f"Checksum mismatch in the package: {name}")
    preview = json.loads(preview_path.read_text(encoding="utf-8"))
    if preview["manifest_sha256"] != digest(manifest_path):
        raise ValueError("The review ran on another package: run it again on this one")
    approved = json.loads(registry.read_text(encoding="utf-8"))
    anchors = json.loads(anchors_path.read_text(encoding="utf-8"))
    same = lambda a, b: {k: v for k, v in a.items() if k != "review"} == {k: v for k, v in b.items() if k != "review"}
    lost = [t for t in approved["assets"] if t not in preview["assets"]]
    if lost:
        raise ValueError(f"The review no longer approves {', '.join(lost)}: see its review.csv")
    changed = [t for t, rule in approved["assets"].items() if not same(rule, preview["assets"][t]) and t not in keep]
    if changed and not replace_existing:
        raise ValueError(f"The review changes approved assets ({', '.join(changed)}): compare their metrics, "
                         "then promote with --replace-existing once the owner approves")
    unknown = [t for t in tickers if t not in preview["assets"]]
    if unknown:
        pending = {t: preview.get("pending", {}).get(t, "not reviewed") for t in unknown}
        raise ValueError(f"Not approved by the review: {pending}")
    replaced = changed if replace_existing else []
    decisions = [t for t in [*tickers, *replaced] if t in preview.get("decisions", {})]
    if decisions and not decision:
        raise ValueError(f"{', '.join(decisions)} need the owner's decision (--decision): "
                         + " | ".join(preview["decisions"][t] for t in decisions))
    today = today or date.today().isoformat()
    for name in [*files, "manifest.json"]:
        target = database / name
        if not target.is_file() or digest(target) != digest(package / name):
            shutil.copyfile(package / name, target)
    approved["manifest_sha256"] = preview["manifest_sha256"]
    for ticker in [*tickers, *replaced]:
        approved["assets"][ticker] = preview["assets"][ticker]
        approved.get("pending", {}).pop(ticker, None)
        approved.get("yahoo_daily", {}).pop(ticker, None)
        approved.get("earlier_history", {}).pop(ticker, None)
        anchors["anchors"][ticker.removesuffix(".SA")] = preview["assets"][ticker]["anchor"]
    for ticker in decisions:
        approved.setdefault("owner_decisions", {}).setdefault("assets", {})[ticker] = (
            f"{preview['decisions'][ticker]} Owner, {today}: {decision}")
    anchors["anchors"] = dict(sorted(anchors["anchors"].items()))
    write_json(registry, approved, 1)
    write_json(anchors_path, anchors, 2)
    return {"promoted": list(tickers), "replaced": replaced,
            "manifest_sha256": approved["manifest_sha256"]}


def seal_overrides(package=ROOT / "fundamentals"):
    """Record a new overrides.json in the Fundamentals runtime manifest.

    The monthly refresh stops when a manifest-covered file differs from its digest
    (``fundamentals.config.methodology_integrity``). A new asset's model entry is data declared by its
    business model, not a methodology revision, so only ``overrides.json`` may have changed.
    """
    path = package / "freeze" / "runtime_candidate.json"
    raw = path.read_bytes()
    runtime = json.loads(raw)
    actual = {name: hashlib.sha256((package / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
              for name in runtime["files"] if (package / name).is_file()}
    changed = sorted(name for name, sha256 in runtime["files"].items() if actual.get(name) != sha256)
    if changed != ["overrides.json"]:
        raise ValueError(f"Only overrides.json may change here; changed: {changed or 'nothing'}")
    code = hashlib.sha256()
    for name, sha256 in sorted(actual.items()):
        code.update(name.encode())
        code.update(sha256.encode())
    text = raw.decode("utf-8")
    for old, new in ((runtime["files"]["overrides.json"], actual["overrides.json"]),
                     (runtime["frozen_code_sha256"], code.hexdigest())):
        if text.count(old) != 1:
            raise ValueError("Unexpected runtime manifest layout")
        text = text.replace(old, new)
    path.write_bytes(text.encode("utf-8"))
    return {"overrides.json": actual["overrides.json"], "frozen_code_sha256": code.hexdigest()}


def fundamentals_check(ticker):
    """Model, runtime integrity and, for a Brazilian company, its CVM CNPJ and BCB conglomerate."""
    from fundamentals import sources_cvm as cvm, sources_reg as reg
    from fundamentals.build import _cnpj_root
    from fundamentals.config import methodology_integrity
    from fundamentals.universe import dashboard_universe

    company = next((c for c in dashboard_universe() if c.ticker == ticker), None)
    if company is None:
        raise ValueError(f"{ticker} is not in finance_stocks.py")
    report = {"model": company.model, "market": company.market, "integrity_ok": methodology_integrity()["ok"]}
    if company.market != "BR" or company.model in ("na", "not_company"):
        return report
    today = date.today()
    securities = None
    for year in (today.year, today.year - 1):
        try:  # the current year's archive may not exist yet in January
            cvm.download("fca", year)
            securities = cvm.load_fca_securities(year)
            break
        except (OSError, zipfile.BadZipFile):
            continue
    if securities is None:
        raise RuntimeError("CVM FCA securities file unavailable")
    rows = securities[securities["Codigo_Negociacao"] == ticker.removesuffix(".SA").upper()]
    # A ticker missing from the FCA file needs "cnpj" and "identity_note" in overrides.json (BPAC11).
    report["cnpj"] = company.cnpj or (rows["CNPJ_Companhia"].iloc[0] if len(rows) else None)
    if company.model == "bank" and report["cnpj"]:
        year, month = today.year, (today.month - 1) // 3 * 3
        for _ in range(4):  # IF.data publishes a quarter two or three months after it ends
            if month == 0:
                year, month = year - 1, 12
            codes = reg.conglomerates_for_root(_cnpj_root(report["cnpj"]), year * 100 + month, name_hint=company.name)
            if codes.get("prudential"):
                report["bcb"] = {"anomes": year * 100 + month} | codes
                break
            month -= 3
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    yahoo = commands.add_parser("yahoo", help="Download daily Yahoo bars for the review")
    yahoo.add_argument("out", type=Path)
    yahoo.add_argument("tickers", nargs="*", help="Default: every Brazilian asset in finance_stocks.py")
    diff = commands.add_parser("diff-ledger", help="Compare two events.csv.gz")
    diff.add_argument("old", type=Path)
    diff.add_argument("new", type=Path)
    diff.add_argument("--until", help="Last archived session: later rows do not change any history")
    diff.add_argument("--show", type=int, default=10, help="Rows to list per issuer")
    move = commands.add_parser("promote", help="Copy a reviewed package and register approved assets")
    move.add_argument("package", type=Path)
    move.add_argument("preview", type=Path, help="registry_preview.json from the review")
    move.add_argument("tickers", nargs="*")
    move.add_argument("--decision", help="The owner's approval of a start the review marks as a decision")
    move.add_argument("--replace-existing", action="store_true",
                      help="Accept the review's new rules for assets already approved (owner approved)")
    move.add_argument("--keep", nargs="*", default=[], metavar="TICKER",
                      help="Approved assets that keep their current rule (owner's choice)")
    commands.add_parser("fundamentals-seal", help="Record a changed fundamentals/overrides.json in the runtime manifest")
    check = commands.add_parser("fundamentals-check", help="Model, integrity, CVM CNPJ and BCB conglomerate of a ticker")
    check.add_argument("ticker")
    args = parser.parse_args()
    if args.command == "fundamentals-seal":
        print(json.dumps(seal_overrides(), indent=1))
        return
    if args.command == "fundamentals-check":
        print(json.dumps(fundamentals_check(args.ticker), indent=1, default=str))
        return
    if args.command == "yahoo":
        tickers = args.tickers
        if not tickers:
            from finance_stocks import assets
            tickers = [a["ticker"] for a in assets if a.get("setor") == "Brasil"]
        missing = fetch_yahoo(args.out, tickers)
        print(f"{len(tickers)} tickers; missing: {missing or 'none'}")
    elif args.command == "diff-ledger":
        report = diff_ledger(args.old, args.new, args.until)
        if not report:
            print("Same ledger rows (retrieval dates aside).")
        for root, item in report.items():
            tag = "new issuer" if item["new_issuer"] else f"{item['archived']} rows up to the archive's end"
            print(f"{root}: +{item['added']} -{item['removed']} ({tag})")
            if not item["new_issuer"]:
                for change, row in item["rows"][:args.show]:
                    print(f"   {change}: " + " ".join(row[1:7]))
    else:
        result = promote(args.package, args.preview, args.tickers, decision=args.decision,
                         replace_existing=args.replace_existing, keep=args.keep)
        print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
