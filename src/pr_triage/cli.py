"""The `triage` command."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from . import assess, checkout, config, context, db, github, importmd, sync


def dump(value) -> None:
    json.dump(value, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


def cmd_serve(cfg: config.Config, args) -> None:
    import uvicorn

    from . import server

    print(f"http://127.0.0.1:{args.port}/", flush=True)
    uvicorn.run(server.app(cfg), host="127.0.0.1", port=args.port, log_level="warning")


def cmd_sync(cfg: config.Config, args) -> None:
    conn = db.connect(cfg.db_path)
    client = github.Client(github.token(cfg.root))
    for repo in cfg.select(args.slug):
        r = sync.sync_repo(client, conn, cfg, repo)
        print(
            f"{r['slug']}: {r['open']} open PRs, {r['closed']} newly closed, "
            f"{r['deleted']} deleted, "
            f"{r['unsnoozed']} snoozes cleared; GraphQL cost {r['cost']} "
            f"({r['remaining']} left); {r['seconds']} s"
        )
        print(
            f"  conflict check: {r['conflicts_checked']} PRs merged in the checkout, "
            f"{r['conflicts_unknown']} unknown; {r['git_seconds']} s"
        )
        if r["permissions"] is None:
            print(
                "  GitHub refused the collaborator permissions; the stored map is used.",
                file=sys.stderr,
            )
        else:
            print(f"  permissions: {r['permissions']} collaborators")
        if r["git_error"]:
            print(f"  {r['git_error']}", file=sys.stderr)


def cmd_worklist(cfg: config.Config, args) -> None:
    conn = db.connect(cfg.db_path)
    dump([item for r in cfg.select(args.slug) for item in db.worklist(conn, r.slug, args.all)])


def cmd_context(cfg: config.Config, args) -> None:
    conn = db.connect(cfg.db_path)
    client = github.Client(github.token(cfg.root))
    dump(context.build(client, conn, cfg.repo(args.slug), args.numbers))


def cmd_fetch(cfg: config.Config, args) -> None:
    repo = cfg.repo(args.slug)
    if repo.checkout is None:
        raise SystemExit(f"{repo.slug} has no checkout in triage.toml")
    conn = db.connect(cfg.db_path)
    bases = {}
    for n in args.numbers:
        row = db.row(conn, repo.slug, n)
        if row is None:
            raise SystemExit(f"#{n} is not in the database; run `triage sync`")
        bases[n] = row["base_ref"]
    try:
        checkout.fetch(repo, bases)
    except subprocess.CalledProcessError as e:
        raise SystemExit(f"git fetch failed:\n{e.stderr}") from e
    for n in args.numbers:
        print(f"git -C {repo.checkout} diff refs/triage/base-{bases[n]}...refs/triage/pr-{n}")


def cmd_submit(cfg: config.Config, args) -> None:
    conn = db.connect(cfg.db_path)
    failed = False
    for path in args.files:
        try:
            items = json.loads(Path(path).read_text())
        except (OSError, json.JSONDecodeError) as e:
            print(f"{path}: rejected: {e}", file=sys.stderr)
            failed = True
            continue
        if errs := assess.check(conn, items):
            print(f"{path}: rejected, {len(errs)} errors:", file=sys.stderr)
            for e in errs:
                print(f"  {e}", file=sys.stderr)
            failed = True
            continue
        for w in assess.submit(conn, items):
            print(f"{path}: warning: {w}", file=sys.stderr)
        print(f"{path}: stored {len(items)} assessments")
    if failed:
        raise SystemExit(1)


def cmd_schema(cfg: config.Config, args) -> None:
    dump(assess.SCHEMA)


def cmd_import_markdown(cfg: config.Config, args) -> None:
    conn = db.connect(cfg.db_path)
    report = importmd.run(conn, cfg.repo(args.slug).slug, cfg.me, Path(args.file).read_text())
    print(f"imported {report['imported']} assessments")
    for number, reason in report["skipped"]:
        print(f"skipped #{number}: {reason}")
    for note, count in sorted(report["defaults"].items()):
        print(f"{count} x {note}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="triage", description="Triage of open GitHub PRs.")
    parser.add_argument("--config", type=Path, help="path of triage.toml (default: search up)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="start the server and print the URL")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("sync", help="sync one repository or all from GitHub")
    p.add_argument("slug", nargs="?")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("worklist", help="print the PRs to assess as JSON")
    p.add_argument("slug", nargs="?")
    p.add_argument("--all", action="store_true", help="include fresh PRs")
    p.set_defaults(func=cmd_worklist)

    p = sub.add_parser("context", help="print facts and conversation of PRs as JSON")
    p.add_argument("slug")
    p.add_argument("numbers", nargs="+", type=int)
    p.set_defaults(func=cmd_context)

    p = sub.add_parser("fetch", help="fetch PR heads and their base into the checkout")
    p.add_argument("slug")
    p.add_argument("numbers", nargs="+", type=int)
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("submit", help="validate and store assessments from JSON files")
    p.add_argument("files", nargs="+")
    p.set_defaults(func=cmd_submit)

    p = sub.add_parser("schema", help="print the assessment JSON Schema")
    p.set_defaults(func=cmd_schema)

    p = sub.add_parser("import-markdown", help="import a triage.md file as assessments")
    p.add_argument("slug")
    p.add_argument("file")
    p.set_defaults(func=cmd_import_markdown)

    args = parser.parse_args()
    cfg = config.load(args.config or config.find())
    args.func(cfg, args)
