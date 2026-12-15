"""The `triage` command."""

import argparse
import json
import subprocess
import sys
import threading
from pathlib import Path

from . import checkout, codex, config, context, db, github, store, sync, triage_pass


def dump(value) -> None:
    json.dump(value, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


def cmd_serve(cfg: config.Config, args) -> None:
    import uvicorn

    from . import server

    print(f"http://127.0.0.1:{args.port}/", flush=True)
    app = server.app(cfg, warm=True, hosts=args.allow_host)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


def store_cycle(cfg: config.Config) -> bool:
    """Run a cycle with the store, if there is one, and print its report. Return False if it
    failed."""
    if cfg.store is None:
        return True
    try:
        r = store.run(cfg)
    except Exception as e:
        print(f"store: failed: {type(e).__name__}: {e}", file=sys.stderr)
        return False
    lost = f"{r['lost']} local values lost" + (" (see var/store-lost.jsonl)" if r["lost"] else "")
    print(f"store: {r['merged']} merged, {r['put']} put, {r['deleted']} deleted, {lost}")
    for e in r["errors"]:
        print(f"  {e}", file=sys.stderr)
    return not r["errors"]


def cmd_store(cfg: config.Config, args) -> None:
    if cfg.store is None:
        raise SystemExit(f"no [store] in {cfg.root / 'triage.local.toml'}")
    if not store_cycle(cfg):
        raise SystemExit(1)


def cmd_sync(cfg: config.Config, args) -> None:
    store_cycle(cfg)
    conn = db.connect(cfg.db_path)
    client = github.Client(github.token(cfg.root))
    for repo in cfg.select(args.slug):
        r = sync.sync_repo(client, conn, cfg, repo, quick=args.quick)
        print(
            f"{r['slug']}: {r['open']} open PRs ({r['read']} read in full), "
            f"{r['closed']} newly closed, "
            f"{r['deleted']} deleted, "
            f"{r['unsnoozed']} snoozes cleared; GraphQL cost {r['cost']} "
            f"({r['remaining']} left); {r['seconds']} s"
        )
        print(
            f"  conflict check: {r['conflicts_checked']} PRs merged in the checkout, "
            f"{r['conflicts_unknown']} unknown; {r['git_seconds']} s"
        )
        print(f"  diff ids: {r['diff_ids']} computed; {r['diff_id_seconds']} s")
        if args.quick:
            print("  permissions: the stored map is used.")
        elif r["permissions"] is None:
            print(
                "  GitHub refused the collaborator permissions; the stored map is used.",
                file=sys.stderr,
            )
        else:
            print(f"  permissions: {r['permissions']} collaborators")
        if r["git_error"]:
            print(f"  {r['git_error']}", file=sys.stderr)
    store_cycle(cfg)


def cmd_context(cfg: config.Config, args) -> None:
    conn = db.connect(cfg.db_path)
    client = github.Client(github.token(cfg.root))
    dump(context.build(client, conn, cfg.repo(args.slug), args.numbers))


def cmd_fetch(cfg: config.Config, args) -> None:
    repo = cfg.repo(args.slug)
    if repo.checkout is None:
        raise SystemExit(f"{repo.slug} has no checkout in triage.toml")
    conn = db.connect(cfg.db_path)
    bases, rows = {}, {}
    for n in args.numbers:
        row = db.row(conn, repo.slug, n)
        if row is None:
            raise SystemExit(f"#{n} is not in the database; run `triage sync`")
        bases[n] = row["base_ref"]
        rows[n] = row
    try:
        checkout.fetch(repo, bases)
    except subprocess.CalledProcessError as e:
        raise SystemExit(f"git fetch failed:\n{e.stderr}") from e
    for n, row in rows.items():
        head, base = row["head_sha"], row.get("base_sha")
        if not base or None in checkout.resolve(repo.checkout, [head, base]).values():
            raise SystemExit(f"#{n}: the synced commits are unavailable; sync and fetch again")
        print(f"git -C {repo.checkout} diff {base}...{head}")


def cmd_assess(cfg: config.Config, args) -> None:
    if args.numbers and args.slug is None and len(cfg.repos) > 1:
        raise SystemExit("--pr needs a repository slug")
    if args.numbers and args.all:
        raise SystemExit("--pr and --all exclude each other")
    if args.stale and (args.numbers or args.all):
        raise SystemExit("--stale excludes --pr and --all")
    conn = db.connect(cfg.db_path)
    client = github.Client(github.token(cfg.root))
    codex.configure(cfg.model_processes)
    selection = {"slug": args.slug, "numbers": args.numbers, "stale": args.stale, "all": args.all}

    def progress(status):
        done, total, failed, skipped = (status[k] for k in ("done", "total", "failed", "skipped"))
        line = f"\r{done}/{total} done, {failed} failed, {skipped} skipped"
        print(line, end="", file=sys.stderr, flush=True)

    report = triage_pass.run(
        cfg, conn, client, selection, threading.Event(), progress, args.model, args.dry_run
    )
    print(file=sys.stderr)
    if args.dry_run:
        for d in report["documents"]:
            omitted = ", ".join(f"{o['path']} ({o['why']})" for o in d["omitted"])
            diff = "complete" if d["diff_complete"] else d["error"] or f"omitted: {omitted}"
            print(f"{d['repo']}#{d['number']}: {d['chars']} chars; diff {diff}")
    else:
        print(
            f"{report['assessed']} assessed, {len(report['failed'])} failed, "
            f"{len(report['skipped'])} skipped (changed since sync), "
            f"{report['retried']} retried, {report['cut']} with cut texts"
        )
        print("usage: " + ", ".join(f"{k} {v}" for k, v in sorted(report["usage"].items())))
        print(f"cost that claude reports: ${report['cost_usd']:.2f}")
        for f in report["flags"]:
            print(f"  {f['repo']}#{f['number']}: {', '.join(f['flags'])}")
        if report["stopped"]:
            print(f"stopped: {report['stopped']}", file=sys.stderr)
    for f in report["failed"]:
        print(f"  failed {f['repo']}#{f['number']}: {f['reason']}", file=sys.stderr)
    for f in report["skipped"]:
        print(f"  skipped {f['repo']}#{f['number']}", file=sys.stderr)
    if not args.dry_run:
        store_cycle(cfg)


def main() -> None:
    parser = argparse.ArgumentParser(prog="triage", description="Triage of open GitHub PRs.")
    parser.add_argument("--config", type=Path, help="path of triage.toml (default: search up)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="start the server and print the URL")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument(
        "--allow-host",
        action="append",
        default=[],
        metavar="NAME",
        help="also accept requests for this host name, such as the name of a proxy in front",
    )
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("sync", help="sync one repository or all from GitHub")
    p.add_argument("slug", nargs="?")
    p.add_argument("--quick", action="store_true", help="read in full only the changed PRs")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("store", help="merge with the store and put the local changes")
    p.set_defaults(func=cmd_store)

    p = sub.add_parser("context", help="print facts and conversation of PRs as JSON")
    p.add_argument("slug")
    p.add_argument("numbers", nargs="+", type=int)
    p.set_defaults(func=cmd_context)

    p = sub.add_parser("fetch", help="fetch PR heads and their base into the checkout")
    p.add_argument("slug")
    p.add_argument("numbers", nargs="+", type=int)
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("assess", help="run the triage pass on the stale open PRs")
    p.add_argument("slug", nargs="?")
    p.add_argument("--pr", dest="numbers", type=int, action="append", default=[], metavar="N")
    p.add_argument(
        "--stale",
        action="append",
        choices=db.STALE,
        default=[],
        help="only the PRs with this value of stale; repeat for more (default: all three)",
    )
    p.add_argument("--all", action="store_true", help="also the fresh open PRs")
    p.add_argument("--dry-run", action="store_true", help="build the inputs and run no model")
    p.add_argument("--model", default=triage_pass.MODEL)
    p.set_defaults(func=cmd_assess)

    args = parser.parse_args()
    cfg = config.load(args.config or config.find())
    args.func(cfg, args)
