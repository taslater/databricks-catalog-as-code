"""The `ucmodel` command line: take a snapshot of a catalog, and compare two snapshots."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

from . import report
from .progress import Progress
from .snapshot import LINEAGE_CHOICES, LINEAGE_HELP, SnapshotError, load, take, write
from .workspace import NoCredentials, Workspace


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ucmodel",
                                     description="Snapshots of a Unity Catalog, and reports.")
    parser.add_argument("--profile",
                        help="Databricks CLI profile. Without one, DATABRICKS_* variables are used")
    parser.add_argument("-q", "--quiet", action="store_true",
                        help="don't write progress to stderr")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("snapshot", help="read a catalog and write it to a file")
    p.add_argument("--catalog", required=True)
    p.add_argument("--schema", action="append",
                   help="a schema to read. Give it once for each (default: every schema but "
                        "information_schema)")
    p.add_argument("-o", "--out", default="snapshots/",
                   help="the file, or the folder to name one in (default: snapshots/)")
    p.add_argument("--lineage", choices=LINEAGE_CHOICES, metavar="{rest,warehouse,none}",
                   help="where lineage comes from, with no default. rest: the lineage API, about "
                        "one call per table plus one per column, slow on big schemas. warehouse: "
                        "a few queries on the system tables, needs --warehouse and read access "
                        "to system.access, and also reads query history, the jobs and table "
                        "sizes. none: no lineage")
    p.add_argument("--no-lineage", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--warehouse", metavar="ID",
                   help="a SQL warehouse, to read tags, grants and functions for the whole "
                        "catalog in a few queries rather than in calls per object. With "
                        "--lineage warehouse it also reads lineage")
    p.add_argument("--no-history", action="store_true",
                   help="with --lineage warehouse, don't read query history or the jobs")

    p = sub.add_parser("diff", help="report what changed between two snapshots. Exits 1 "
                                    "when anything did")
    p.add_argument("old", type=Path)
    p.add_argument("new", type=Path)
    p.add_argument("--format", choices=("text", "markdown", "json"), default="text")

    args = parser.parse_args(argv)
    try:
        if args.command == "diff":
            return cmd_diff(args)
        args.lineage = _lineage_choice(args)
        return cmd_snapshot(Workspace.connect(args.profile, args.warehouse), args)
    except (NoCredentials, SnapshotError) as e:
        print(f"ucmodel: {e}", file=sys.stderr)
        return 2


def _lineage_choice(args: argparse.Namespace) -> str:
    """The lineage source asked for, with `--no-lineage` as the old spelling of `none`."""
    if args.no_lineage:
        if args.lineage not in (None, "none"):
            raise SnapshotError("--no-lineage means --lineage none, which --lineage "
                                f"{args.lineage} contradicts")
        return "none"
    if args.lineage is None:
        raise SnapshotError(LINEAGE_HELP)
    if args.lineage == "warehouse" and not args.warehouse:
        raise SnapshotError("--lineage warehouse needs a SQL warehouse: pass --warehouse ID")
    return str(args.lineage)


def _said(key: str, obj: dict) -> str:
    """An object's kind as a count names it: an object outside the model by its type,
    as in `materialized view` or `external delta table`."""
    kind = key.split(":")[0]
    if kind != "unsupported":
        return kind
    words = obj["type"].lower().replace("_", " ")
    return words if words.endswith(("table", "view", "volume")) else f"{words} table"


def cmd_snapshot(ws: Workspace, args: argparse.Namespace) -> int:
    """Prints the file's path, and what it holds on stderr."""
    start = time.monotonic()
    s = take(ws, args.catalog, args.schema, lineage_from=args.lineage,
             with_history=not args.no_history,
             progress=Progress.off() if args.quiet else Progress())
    path = write(s, args.out)
    kinds = Counter(_said(key, obj) for key, obj in s.model.items())
    held = ", ".join(f"{n} {k}{'s' if n != 1 else ''}" for k, n in sorted(kinds.items()))
    if s.lineage is None:
        held += "; no lineage"
    else:
        held += (f"; lineage: {len(s.lineage.tables)} table edges, "
                 f"{len(s.lineage.columns)} column edges")
        if s.lineage.writes is not None:
            held += f", {len(s.lineage.writes)} statements from query history"
        if s.lineage.queries:
            held += f", {len(s.lineage.queries)} queries that join"
        if s.lineage.jobs:
            held += f", {len(s.lineage.jobs)} job{'s' if len(s.lineage.jobs) != 1 else ''}"
        if s.lineage.sizes is not None:
            held += f"; sizes of {len(s.lineage.sizes)} tables"
    print(f"{s.describe()}: {held or 'nothing'}, read in {time.monotonic() - start:.1f} s",
          file=sys.stderr)
    print(path)
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    r = report.diff(load(args.old), load(args.new))
    if args.format == "json":
        print(json.dumps(report.to_json(r), indent=2))
    else:
        print(report.markdown(r) if args.format == "markdown" else report.text(r))
    return 0 if r.empty else 1
