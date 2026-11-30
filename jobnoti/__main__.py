"""job-noti: watch job boards and send one Discord alert per new matching posting.

  python -m jobnoti run                 fetch, notify, save state
  python -m jobnoti run --dry-run       print the notifications instead of sending (state is not saved)
  python -m jobnoti check               test every board, report dead/empty/failing ones
  python -m jobnoti gen-companies       regenerate companies.yaml from data/companies_master.csv
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import sys

from .check import check_boards, format_report
from .config import load_companies, load_config
from .csv2yaml import generate
from .notify import DiscordWebhook, NotifyError
from .runner import Runner, make_http
from .state import State


def log(msg: str) -> None:
    print(msg, flush=True)


def _select(boards, only):
    if not only:
        return boards
    pats = [p.strip() for p in only.split(",") if p.strip()]
    return [b for b in boards if any(fnmatch.fnmatch(b.key, p) or fnmatch.fnmatch(b.ats, p) for p in pats)]


def cmd_run(args) -> int:
    cfg = load_config(args.config)
    boards = _select(load_companies(args.companies), args.only)
    notifier = None
    if not args.dry_run:
        url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        if not url:
            log("DISCORD_WEBHOOK_URL is not set: nothing fetched, state untouched. Use --dry-run to preview.")
            return 2
        try:
            notifier = DiscordWebhook(url, cfg["mention_user_ids"])
        except NotifyError as e:
            log(str(e))
            return 2
    state = State.load(args.state)
    runner = Runner(cfg, boards, state, log=log)
    sent = runner.run(dry_run=args.dry_run, notifier=notifier, no_seed=args.no_seed, limit=args.limit,
                      ignore_schedule=args.all_boards)
    r = runner.report
    if args.dry_run:
        n_ids = len(cfg["mention_user_ids"])
        log("")
        log(f"===== DRY RUN: {len(sent)} notification(s) would be sent =====")
        for i, n in enumerate(sent, 1):
            log(f"\n--- [{i}] ---")
            log(n.render_text(n_ids))
            if args.show_payload:
                payload = {"content": " ".join(f"<@user{k + 1}>" for k in range(n_ids)), "embeds": [n.embed()],
                           "allowed_mentions": {"parse": [], "users": [f"user{k + 1}" for k in range(n_ids)]}}
                log(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        state.save(args.state)
    log("")
    log(f"Boards: {r.boards_ok} ok, {r.boards_seeded} seeded (first run, silent), {len(r.boards_gone)} gone, "
        f"{len(r.boards_error)} errors, {len(r.boards_suspect)} suspicious, {r.boards_skipped} skipped as gone, "
        f"{r.boards_not_due} not due on their schedule, {len(r.boards_deferred)} deferred (out of time, due next run)")
    log(f"Postings: {r.new_matching} new matching, {r.notified} {'previewed' if args.dry_run else 'sent'}, "
        f"{r.skipped_old} too old, {r.skipped_dup} duplicates, {r.skipped_location} location-filtered, {r.send_failed} send failures")
    for b, msg in r.boards_error[:40]:
        log(f"  error  {b.key}: {msg[:150]}")
    for b, msg in r.boards_gone[:40]:
        log(f"  gone   {b.key}: {msg[:150]}")
    for b, msg in r.boards_suspect[:40]:
        log(f"  suspect {b.key}: {msg[:150]}")
    return 1 if r.send_failed else 0


def cmd_check(args) -> int:
    cfg = load_config(args.config)
    boards = _select(load_companies(args.companies), args.only)
    log(f"Checking {len(boards)} boards...")
    rows = check_boards(cfg, boards, make_http(cfg), log=log)
    report = format_report(rows)
    log(report)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(report + "\n")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=1)
    return 0


def cmd_gen(args) -> int:
    text = generate(args.csv)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(text)
    log(f"Wrote {args.out}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="jobnoti", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--companies", default="companies.yaml")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="fetch boards and send notifications")
    r.add_argument("--dry-run", action="store_true", help="print notifications instead of sending; state is not saved")
    r.add_argument("--state", default=os.environ.get("JOBNOTI_STATE", "state/state.json"))
    r.add_argument("--only", help="comma-separated glob(s) on ats/board, e.g. 'greenhouse/*,lever'")
    r.add_argument("--all-boards", action="store_true", help="fetch every board now, ignoring per-platform schedules")
    r.add_argument("--no-seed", action="store_true", help="dry-run preview: treat boards without state as already seeded")
    r.add_argument("--limit", type=int, help="dry-run preview: show only the N most recent notifications")
    r.add_argument("--show-payload", action="store_true", help="dry-run: also print the Discord JSON payload")
    r.set_defaults(func=cmd_run)

    c = sub.add_parser("check", help="test every board and report dead or empty ones")
    c.add_argument("--only")
    c.add_argument("--report", help="also write the report to this file")
    c.add_argument("--json", help="also write per-board rows as JSON")
    c.set_defaults(func=cmd_check)

    g = sub.add_parser("gen-companies", help="regenerate companies.yaml from the CSV")
    g.add_argument("--csv", default="data/companies_master.csv")
    g.add_argument("--out", default="companies.yaml")
    g.set_defaults(func=cmd_gen)

    args = p.parse_args(argv)
    if args.cmd == "run" and not args.dry_run and (args.no_seed or args.limit is not None):
        p.error("--no-seed and --limit are preview options: use them with --dry-run")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
