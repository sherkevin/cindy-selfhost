"""List literal network hosts in a pinned public native client tree. No network or file execution."""

import argparse
from collections import Counter
import csv
import io
from pathlib import Path
import re
import subprocess


REV = "49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815"
ROOTS = (
    "apps/desktop/src/",
    "apps/mobile/app/",
    "apps/mobile/src/",
    "apps/mobile/modules/",
    "apps/mobile/plugins/",
    "packages/device-link/src/",
)
SUFFIXES = {
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".java",
    ".kt",
    ".swift",
    ".m",
    ".mm",
    ".xml",
    ".gradle",
}
LITERAL = re.compile(
    r"\b(https?|wss?)://([a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)(?=[/:?'\x22`#\s,)>]|$)", re.I
)


def selected(path):
    if path.startswith("apps/desktop/vite.") and path.endswith(".config.ts"):
        return True
    if path == "apps/mobile/app.config.js":
        return True
    if not path.startswith(ROOTS) or Path(path).suffix not in SUFFIXES:
        return False
    skip = (
        "/__tests__/",
        "/fixtures/",
        "/test/",
        "/tests/",
        "/__mocks__/",
        "/vendor/",
        "/locales/",
        ".spec.",
        ".test.",
        ".min.",
        ".d.ts",
    )
    return not any(piece in path for piece in skip)


def scan(repo):
    git = ["git", "-C", str(repo)]
    tree = (
        subprocess.check_output([*git, "ls-tree", "-r", "-z", REV]).decode().split("\0")
    )
    files = []
    for entry in filter(None, tree):
        header, path = entry.split("\t", 1)
        if selected(path):
            files.append((header.split()[2], path))
    rows = []
    with subprocess.Popen(
        [*git, "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as blobs:
        for oid, path in files:
            blobs.stdin.write((oid + "\n").encode("ascii"))
            blobs.stdin.flush()
            ident, kind, size = blobs.stdout.readline().split()
            if kind != b"blob" or ident.decode() != oid:
                raise ValueError(path)
            data = blobs.stdout.read(int(size))
            if blobs.stdout.read(1) != b"\n":
                raise ValueError(path)
            for n, line in enumerate(
                data.decode("utf-8", errors="replace").splitlines(), 1
            ):
                visible = (
                    "comment"
                    if line.lstrip().startswith(("//", "/*", "*", "<!--"))
                    else "source-or-inline-comment"
                )
                hits = {(a.lower(), b.lower()) for a, b in LITERAL.findall(line)}
                rows.extend(
                    (path, str(n), visible, scheme, host)
                    for scheme, host in sorted(hits)
                )
        blobs.stdin.close()
    return len(files), rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check", type=Path)
    args = parser.parse_args()
    files, rows = scan(args.repository)
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter="\t", lineterminator="\n")
    writer.writerow(["source", "line", "context", "scheme", "host"])
    writer.writerows(rows)
    if args.output:
        args.output.write_bytes(out.getvalue().encode("utf-8"))
    if (
        args.check
        and args.check.read_text("utf-8").splitlines() != out.getvalue().splitlines()
    ):
        raise SystemExit("Host inventory differs")
    counts = Counter(r[2] for r in rows)
    print(
        f"scanned={files} observations={len(rows)} literal_hosts={len({r[4] for r in rows})} context={dict(counts)}"
    )


if __name__ == "__main__":
    main()
