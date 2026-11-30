"""Verify feature inventory, published source anchors and the checked-in wire index."""

import argparse
from collections import Counter
import csv
from pathlib import Path
import re
import subprocess


HERE = Path(__file__).resolve().parent
REVISION = "49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815"


def records(name):
    with (HERE / name).open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    if not rows or any(None in row or not all(row.values()) for row in rows):
        raise ValueError(f"{name}: empty, missing or unexpected fields")
    return rows


def verify(repo, compiler):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args]).decode("utf-8")

    paths = set(git("ls-tree", "-r", "-t", "--name-only", REVISION).splitlines())
    features = records("features.tsv")
    ids = set()
    for row in features:
        feature_id = row["id"]
        if not re.fullmatch(r"[A-Z][0-9]{2}", feature_id) or feature_id in ids:
            raise ValueError(f"Invalid or duplicate feature ID: {feature_id}")
        ids.add(feature_id)
        if row["evidence_type"] not in {"source", "release", "website", "requirement"}:
            raise ValueError("Unknown source type: " + feature_id)
        if row["evidence_type"] == "website":
            if not row["upstream"].startswith("https://cindy.app/"):
                raise ValueError("Unknown marketing source: " + feature_id)
        elif row["upstream"] not in paths:
            raise ValueError("Missing upstream path: " + feature_id)
        if row["selfhost_status"] not in {"未验", "局部", "已验"}:
            raise ValueError("Unknown acceptance state: " + feature_id)
        if row["selfhost_status"] != "未验":
            evidence = (HERE.parent / row["local_evidence"]).resolve()
            if not evidence.is_relative_to(HERE.parent) or not evidence.is_file():
                raise ValueError("Missing self-host evidence: " + feature_id)
    rules = records("rules.tsv")
    rule_ids = {row["rule"] for row in rules}
    if len(rule_ids) != len(rules):
        raise ValueError("Duplicate rule")
    upstream_rules = {Path(p).stem for p in paths if Path(p).parent.as_posix() == "docs/product-rules"
                      and p.endswith(".md") and not p.endswith("/README.md")}
    if upstream_rules != rule_ids:
        raise ValueError("Unmatched rule entries: " + str(sorted(upstream_rules ^ rule_ids)))
    for row in rules:
        if set(row["features"].split(",")) - ids:
            raise ValueError("Rule has unknown feature: " + row["rule"])
    wires = records("wire.tsv")
    source_lines = {}
    for filename in sorted({row["source"] for row in wires}):
        if filename not in paths:
            raise ValueError("Missing wire source: " + filename)
        source_lines[filename] = len(git("show", f"{REVISION}:{filename}").splitlines())
    for row in wires:
        if not 1 <= int(row["line"]) <= source_lines[row["source"]]:
            raise ValueError("Invalid wire anchor: " + row["source"])
    if compiler:
        generated = subprocess.check_output([
            "node", str(HERE / "discover.mjs"), str(repo), str(compiler),
        ]).decode("utf-8").splitlines()
        if generated != (HERE / "wire.tsv").read_text(encoding="utf-8").splitlines():
            raise ValueError("wire.tsv differs from the pinned source scan")
    print("features", len(features), "areas", len({row["area"] for row in features}),
          "product-rule files", len(rules), "source adapters", len(source_lines))
    print("wire observations", dict(Counter(row["signal"] for row in wires)))
    print("acceptance rows", dict(Counter(row["selfhost_status"] for row in features)))
    print("AST snapshot reproduced" if compiler else "AST snapshot not regenerated")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--compiler", type=Path, help="re-run discovery using trusted TypeScript 5.9.3")
    args = parser.parse_args()
    verify(args.repository.resolve(), args.compiler.resolve() if args.compiler else None)
