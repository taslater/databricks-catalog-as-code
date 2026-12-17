"""The `ucatlas` command line."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from ucmodel import lineage
from ucmodel.progress import Progress
from ucmodel.snapshot import LINEAGE_CHOICES, LINEAGE_HELP, SnapshotError, load, take, within
from ucmodel.workspace import NoCredentials, Workspace

from .diagram import DiagramError, write_site
from .layout import LayoutError


class NotThere(Exception):
    """A catalog or schema that the workspace, or the snapshot, doesn't have."""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ucatlas", description="Diagrams of a Unity Catalog.")
    parser.add_argument("--profile",
                        help="Databricks CLI profile. Without one, DATABRICKS_* variables are used")
    parser.add_argument("-q", "--quiet", action="store_true",
                        help="don't write progress to stderr")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("draw", help="draw a catalog's schemas and their lineage as a static site")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--catalog", help="read this catalog over REST")
    source.add_argument("--snapshot", type=Path,
                        help="draw a snapshot that `ucmodel snapshot` wrote, with no workspace")
    p.add_argument("--schema", action="append",
                   help="a schema to draw. Give it once for each (default: every schema "
                        "but information_schema, or every schema in the snapshot)")
    p.add_argument("-o", "--out", type=Path, default=Path("site"),
                   help="the folder to write the site to (default: site)")
    p.add_argument("--lineage", choices=LINEAGE_CHOICES, metavar="{rest,warehouse,none}",
                   help="with --catalog, where lineage comes from, with no default. rest: the "
                        "lineage API, about one call per table plus one per column, slow on big "
                        "schemas. warehouse: a few queries on the system tables, needs "
                        "--warehouse and read access to system.access. none: no lineage")
    p.add_argument("--warehouse", metavar="ID",
                   help="with --catalog, a SQL warehouse, to read tags, grants and functions in "
                        "a few queries. With --lineage warehouse it also reads lineage")
    p.add_argument("--no-lineage", action="store_true",
                   help="with --snapshot, leave out the lineage the snapshot holds. With "
                        "--catalog, the same as --lineage none")

    p = sub.add_parser("explore", help="write an interactive explorer of a snapshot: lineage, "
                                       "keys and structure across every schema")
    p.add_argument("--snapshot", type=Path, required=True,
                   help="a snapshot that `ucmodel snapshot` wrote. No workspace is read")
    p.add_argument("--sql", type=Path, action="append", default=[],
                   help="a SQL file, or a folder of them, whose statements write tables "
                        "(INSERT, MERGE, CREATE TABLE ... AS). Give it once for each")
    p.add_argument("-o", "--out", type=Path, default=Path("explorer"),
                   help="the folder to write the explorer to (default: explorer)")
    p.add_argument("--tries", type=int,
                   help="layouts tried per arrangement (default: by the catalog's size)")

    p = sub.add_parser("serve", help="a local UI for the snapshot, diff, draw and plan commands")
    p.add_argument("--snapshots", type=Path, default=Path("snapshots"),
                   help="the folder of snapshots (default: snapshots)")
    p.add_argument("--project", type=Path,
                   help="the ucstate project, for plan previews (default: the current folder, "
                        "if it has a project.yml)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--work", type=Path, default=Path(".ucatlas"),
                   help="where drawings and previews are kept (default: .ucatlas)")

    args = parser.parse_args(argv)
    args.progress = Progress.off() if args.quiet else Progress()
    try:
        if args.command == "serve":
            from .serve import serve
            return serve(args.snapshots, args.project, args.port, args.work)
        if args.command == "explore":
            return cmd_explore(args)
        if args.snapshot:
            return draw_snapshot(args)
        if args.no_lineage:
            if args.lineage not in (None, "none"):
                raise NotThere("--no-lineage means --lineage none, which --lineage "
                               f"{args.lineage} contradicts")
            args.lineage = "none"
        if args.lineage is None:
            raise NotThere(LINEAGE_HELP)
        if args.lineage == "warehouse" and not args.warehouse:
            raise NotThere("--lineage warehouse needs a SQL warehouse: pass --warehouse ID")
        return cmd_draw(Workspace.connect(args.profile, args.warehouse), args)
    except (NoCredentials, NotThere, DiagramError, SnapshotError, LayoutError, OSError) as e:
        print(f"ucatlas: {e}", file=sys.stderr)
        return 2


def cmd_draw(ws: Workspace, args: argparse.Namespace) -> int:
    try:
        s = take(ws, args.catalog, args.schema, lineage_from=args.lineage, with_history=False,
                 progress=args.progress)
    except SnapshotError as e:
        raise NotThere(str(e)) from e
    return _write(s.model, args.catalog, args.out, s.taken_at, s.lineage, args.progress)


def cmd_explore(args: argparse.Namespace) -> int:
    from . import explore

    s = load(args.snapshot)
    if missing := [str(p) for p in args.sql if not p.exists()]:
        raise NotThere(f"no such file or folder: {', '.join(missing)}")
    files = explore.sql_files(args.sql)
    g = explore.graph(s.model, s.catalog, s.taken_at, s.lineage, files, snapshot=s.hash[:12],
                      progress=args.progress)
    page = explore.write(g, args.out, tries=args.tries, progress=args.progress)
    c = explore.counts(g)
    gaps = f"; {c['gaps']} statement{'s' if c['gaps'] != 1 else ''} with lineage gaps" \
        if c["gaps"] else ""
    print(f"wrote {page}: {explore.objects_said(c)}, "
          f"{c['column edges']} column edges{gaps}. To look at it:\n"
          f"  python3 -m http.server --bind 127.0.0.1 --directory {args.out} 8000")
    if not s.lineage:
        print("The snapshot has no lineage, so edges come from SQL only: take one with "
              "--lineage rest or warehouse to add what ran.")
    return 0


def draw_snapshot(args: argparse.Namespace) -> int:
    s = load(args.snapshot)
    model = s.model
    if args.schema:
        if missing := [name for name in args.schema if name not in s.schemas]:
            raise NotThere(f"schema {', '.join(missing)} not in the snapshot {args.snapshot}")
        model = within(model, args.schema)
    found = None if args.no_lineage else s.lineage
    return _write(model, s.catalog, args.out, s.taken_at, found, args.progress)


def _write(model: dict, catalog: str, out: Path, when: datetime,
           found: lineage.Lineage | None, progress: Progress) -> int:
    names = write_site(model, catalog, out, when, found, progress)
    print(f"wrote {len(names)} schema page{'s' if len(names) != 1 else ''} to {out}. "
          "To look at the site:\n"
          f"  python3 -m http.server --bind 127.0.0.1 --directory {out} 8000")
    return 0
