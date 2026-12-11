"""job-noti: watch job boards and send one Discord alert per new posting that matches a profile.

  python -m jobnoti validate          check config.yaml, profiles.yaml, companies.yaml; describe each profile
  python -m jobnoti preview           show what your profiles would match right now (no state, nothing sent)
  python -m jobnoti test-webhook      send one sample alert to DISCORD_WEBHOOK_URL
  python -m jobnoti run               fetch due boards, send new matches (Discord, or rows of the jobs sheet), save state
  python -m jobnoti run --dry-run     same, but print instead of sending and do not save state
  python -m jobnoti setup-sheet       create the jobs sheet's tabs and headers (delivery: sheet)
  python -m jobnoti notify-ratings    send each person on Discord their new jobs, best resume scores first
  python -m jobnoti stats             GitHub minutes this month, runs, jobs found and sent, score spread
  python -m jobnoti check             test every board, report dead/empty/failing ones
  python -m jobnoti gen-companies     rebuild companies.yaml from data/companies_master.csv
"""
from __future__ import annotations

import argparse
from zoneinfo import ZoneInfo
import fnmatch
import json
import os
import sys
import time

from . import dates, health, stats
from .check import check_boards, format_report
from .config import load_companies, load_config, mentions_for
from .csv2yaml import generate
from .notify import DiscordWebhook, Notification, NotifyError, payload
from .profiles import ConfigError
from .ratings import notify_ratings, rating_health, recap_due, send_recaps
from .sheets import RESUMES_TAB, TABS, SheetClient, SheetSink, archive_old_rows, sheet_configured
from .runner import Runner, make_http
from .schedule import last_slot, next_slot, parse_times
from .state import State


def log(msg: str) -> None:
    print(msg, flush=True)


def _select(boards, only):
    if not only:
        return boards
    pats = [p.strip() for p in only.split(",") if p.strip()]
    return [b for b in boards if any(fnmatch.fnmatch(b.key, p) or fnmatch.fnmatch(b.ats, p) for p in pats)]


def _load(args, profiles_filter: str | None = None):
    cfg = load_config(args.config, args.profiles)
    if profiles_filter:
        wanted = [x.strip().lower() for x in profiles_filter.split(",")]
        cfg["profiles"] = [p for p in cfg["profiles"] if p.name.lower() in wanted]
        if not cfg["profiles"]:
            raise ConfigError(f"no profile named {profiles_filter!r}")
    return cfg, _select(load_companies(getattr(args, "check_companies", None) or args.companies), getattr(args, "only", None))


STATUS_THREAD = "job-noti status"


def _webhook(cfg: dict | None = None, state: State | None = None) -> DiscordWebhook:
    """The main webhook. With discord_threads (a forum channel), messages that belong to nobody (health
    alerts, test alerts, delivery: discord cards) go to one "job-noti status" thread, reused via the state."""
    url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not url:
        raise NotifyError("DISCORD_WEBHOOK_URL is not set")
    threads = bool((cfg or {}).get("discord_threads"))
    return DiscordWebhook(url, buttons=bool((cfg or {}).get("apply_button", True)),
                          default_thread=STATUS_THREAD if threads else None,
                          default_thread_id=(state.meta.get("status_thread_id") if state and threads else None))


def _person_hooks(cfg: dict) -> dict[str, DiscordWebhook]:
    """DISCORD_PERSON_WEBHOOKS: JSON {"Alex": "<webhook url>", ...}, one webhook per person, each on a
    channel only that person can see. Names match the Resumes tab (case-insensitively)."""
    raw = os.environ.get("DISCORD_PERSON_WEBHOOKS", "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        log('DISCORD_PERSON_WEBHOOKS ignored: it must be JSON like {"Alex": "https://discord.com/api/webhooks/..."}')
        return {}
    out = {}
    for name, url in data.items():
        try:
            out[str(name).strip().lower()] = DiscordWebhook(str(url).strip(), buttons=bool(cfg.get("apply_button", True)))
        except NotifyError:
            log(f"DISCORD_PERSON_WEBHOOKS: the entry for {name} is not a Discord webhook URL; ignored")
    return out


def _health_webhook(main: DiscordWebhook | None) -> DiscordWebhook | None:
    """DISCORD_HEALTH_WEBHOOK_URL (e.g. a status channel) when set and valid, else the alerts webhook."""
    url = os.environ.get("DISCORD_HEALTH_WEBHOOK_URL", "").strip()
    if url:
        try:
            return DiscordWebhook(url, default_thread=main.default_thread if main else None)
        except NotifyError as e:
            log(f"DISCORD_HEALTH_WEBHOOK_URL ignored: {e}")
    return main


def _notifier(cfg: dict, state: State | None = None):
    """Where `run` delivers new matches: Discord cards, or rows of the jobs sheet. Returns (notifier,
    webhook for the health alert or None)."""
    if cfg["delivery"] == "sheet":
        sink = SheetSink(SheetClient.from_env(os.environ), max_batch=cfg["sheet_rows_per_append"], log=log)
        try:
            hook = _webhook(cfg, state)
        except NotifyError as e:
            log(f"Health alert off: {e}")
            hook = None
        return sink, hook
    hook = _webhook(cfg, state)
    return hook, hook


def _print_notifications(sent, show_payload: bool) -> None:
    alias: dict[str, str] = {}
    for n in sent:
        for m in n.mentions:
            alias.setdefault(m, f"@user{len(alias) + 1}")  # user ids are never printed
    for i, n in enumerate(sent, 1):
        log(f"\n--- [{i}] ---")
        log(n.render_text(alias))
        if show_payload:
            p = payload(n)
            p["content"] = " ".join(alias[m] for m in n.mentions)
            p["allowed_mentions"]["users"] = [alias[m] for m in n.mentions]
            log(json.dumps(p, indent=2, ensure_ascii=False))


def _summary(r, cfg, preview: bool) -> None:
    log("")
    log(f"Boards: {r.boards_ok} read, {r.boards_unchanged} unchanged since last run, {r.boards_seeded} seeded (first run, silent), "
        f"{r.boards_not_due} not due on their schedule, {len(r.boards_deferred)} deferred to next run (out of time), "
        f"{len(r.boards_gone)} gone, {len(r.boards_error)} errors, {len(r.boards_suspect)} suspicious"
        + (f", {r.boards_platform_skipped} skipped (platform blocking the runner)" if r.boards_platform_skipped else ""))
    log(f"Postings: {r.new_postings} new, {r.details_fetched} detail pages fetched, {r.notified} {'previewed' if preview else 'sent'}, "
        f"{r.skipped_old} too old, {r.skipped_dup} duplicates, {r.send_failed} send failures, "
        f"{r.detail_queued} detail pages to retry" + (f", {r.closed} closed since listed (not sent)" if r.closed else "")
        + (f", {r.posting_errors} postings skipped on errors" if r.posting_errors else ""))
    for p in cfg["profiles"]:
        rej = ", ".join(f"{k} {v}" for k, v in r.rejected[p.name].most_common()) or "none"
        log(f"  profile '{p.name}': {r.matched[p.name]} matched; filtered out by {rej}")
    for label, items in (("error", r.boards_error), ("gone", r.boards_gone), ("suspect", r.boards_suspect)):
        for b, msg in items[:40]:
            log(f"  {label:7} {b.key}: {msg[:150]}")


def cmd_validate(args) -> int:
    cfg, boards = _load(args)
    log(f"config.yaml: {len(cfg['categories'])} categories ({', '.join(cfg['categories'])}), {len(cfg['skills'])} skills")
    log(f"companies.yaml: {len(boards)} boards")
    log(f"Delivery: {cfg['delivery']}" + (" (from JOBNOTI_DELIVERY)" if cfg.get("delivery_from_env") else "")
        + (" (rows of the jobs sheet; notify-ratings pings on Discord)" if cfg["delivery"] == "sheet"
           else " (a Discord card per posting; no Google Sheet needed)"))
    if cfg["delivery"] == "sheet" and not sheet_configured(os.environ):
        log("  Google Sheet not configured (JOB_SHEET_ID and the key): `run` will refuse to start. "
            "JOBNOTI_DELIVERY=discord sends Discord cards without it.")
    log(f"profiles.yaml: {len(cfg['profiles'])} profile(s), all posting to the same webhook:")
    for p in cfg["profiles"]:
        log("  - " + p.describe(list(cfg["categories"])))
    default = cfg["mention_user_ids"]
    log(f"Default mentions: {len(default)} user(s)" + (" (from DISCORD_USER_IDS)" if os.environ.get("DISCORD_USER_IDS") else ""))
    log("OK")
    return 0


def cmd_preview(args) -> int:
    cfg, boards = _load(args, args.profile)
    runner = Runner(cfg, boards, State(), log=log, preview=True)
    sent = runner.run(dry_run=True, limit=args.limit)
    log(f"\n===== PREVIEW: the {len(sent)} most recent matches (last {cfg['max_age_days']} days), nothing sent =====")
    _print_notifications(sent, args.show_payload)
    _summary(runner.report, cfg, preview=True)
    return 0


def cmd_run(args) -> int:
    cfg, boards = _load(args)
    notifier = hook = None
    state = State.load(args.state)
    if not args.dry_run:
        try:
            notifier, hook = _notifier(cfg, state)
        except NotifyError as e:
            log(f"{e}: nothing fetched, state untouched. Use --dry-run or `preview` to try it out."
                + (" To send Discord cards without the sheet, set JOBNOTI_DELIVERY=discord." if cfg["delivery"] == "sheet" else ""))
            return 2
    runner = Runner(cfg, boards, state, log=log, checkpoint=None if args.dry_run else (lambda: state.save(args.state)))
    sent = runner.run(dry_run=args.dry_run, notifier=notifier, ignore_schedule=args.all_boards)
    if state.outbox or state.pending:
        log(f"Queued for the next run: {len(state.outbox)} message(s) to resend, {len(state.pending)} detail page(s) to retry")
    sheet_client = _stats_client(notifier)
    health_hook = None if args.dry_run else _health_webhook(hook)
    if health_hook:
        def extra():
            lines = [stats.minutes_warning(sheet_client, cfg, runner.now)]
            if cfg["delivery"] == "sheet":
                lines += rating_health(sheet_client, cfg, runner.now)
            return lines
        extra = extra if sheet_client else None
        health.maybe_send(state, boards, runner.now, cfg, health_hook, log=log, extra=extra)
    if hook and hook.default_thread_id:
        state.meta["status_thread_id"] = hook.default_thread_id
    if args.dry_run:
        log(f"\n===== DRY RUN: {len(sent)} notification(s) would be sent (state not saved) =====")
        _print_notifications(sent, args.show_payload)
    else:
        state.save(args.state)
    _summary(runner.report, cfg, preview=args.dry_run)
    if not args.dry_run:
        r = runner.report
        stats.record(sheet_client, "run", {
            "boards_read": r.boards_ok + r.boards_unchanged + r.boards_seeded,
            "boards_failing": len(r.boards_error) + len(r.boards_gone) + len(r.boards_suspect),
            "new_postings": r.new_postings,
            ("rows_added" if cfg["delivery"] == "sheet" else "jobs_sent"): r.notified,
            "failures": r.send_failed}, log=log)
    return 1 if runner.report.send_failed else 0


def _stats_client(notifier) -> SheetClient | None:
    """The sheet client for the Stats tab: the jobs sheet's, else one from the environment, else None."""
    if isinstance(notifier, SheetSink):
        return notifier.client
    if sheet_configured(os.environ):
        try:
            return SheetClient.from_env(os.environ)
        except NotifyError:
            return None
    return None


def cmd_stats(args) -> int:
    cfg = load_config(args.config, args.profiles)
    try:
        lines = stats.report(SheetClient.from_env(os.environ), cfg, days=args.days)
    except NotifyError as e:
        log(str(e))
        return 2
    text = "\n".join(lines)
    log(f"```\n{text}\n```" if args.markdown else text)
    return 0


def cmd_test_webhook(args) -> int:
    cfg = load_config(args.config, args.profiles)
    try:
        hook = _webhook(cfg)
        now = time.time()
        sample = dict(company="job-noti", requirements="3+ yrs · Python, AWS · BS in CS", posted="just now",
                      location="McLean, VA", category="Software", sort_key=now, posted_exact=True, workplace="hybrid",
                      layout=cfg["alert_layout"], source="Greenhouse",
                      found=dates.format_short(dates.iso(dates.utcnow()), ZoneInfo(cfg["timezone"]), cfg["timezone_label"]),
                      profiles=[p.name for p in cfg["profiles"]], mentions=mentions_for(cfg["profiles"], cfg["mention_user_ids"]))
        colors = {s["min"]: s["color"] for s in cfg["salary_colors"]}
        hook.send_batch([
            Notification(title="Test alert from job-noti", url="https://github.com", salary="$160k–$180k/yr",
                         summary="If you can read this, the webhook works. Real alerts look like this one.",
                         color=colors.get(150000) if cfg["color_by"] == "salary" else None, **sample),
            Notification(title="Second test card (alerts found together share one message)", url="https://github.com",
                         salary=None, summary="No pay listed: a grey card.",
                         color=0x6B7280 if cfg["color_by"] == "salary" else None, **sample),
        ])
    except NotifyError as e:
        log(str(e))
        return 2
    log("Sent a test alert.")
    return 0


def cmd_setup_sheet(args) -> int:
    load_config(args.config, args.profiles)
    try:
        client = SheetClient.from_env(os.environ)
        done = client.ensure_tabs(TABS, log=log)
        text = client.text_columns(RESUMES_TAB, ["discord_user_id", "discord_thread_id"])
        if text:
            done.append(f"formatted {', '.join(text)} of {RESUMES_TAB} as plain text")
    except NotifyError as e:
        log(str(e))
        return 2
    log("; ".join(done) if done else "The sheet already has every tab and header.")
    log("Next: fill the Resumes tab (name, discord_user_id, profiles, resume_url, active = TRUE).")
    return 0


def cmd_notify_ratings(args) -> int:
    cfg = load_config(args.config, args.profiles)
    if cfg["delivery"] != "sheet":
        # The digest reads the ratings of the jobs sheet; with delivery: discord the cards already went out.
        log(f"delivery is {cfg['delivery']}: no digest to send (jobs go out as Discord cards when found)")
        return 0
    now = dates.utcnow()
    state = State.load(args.state) if args.state else None
    digest = True
    if args.due_only:
        # Hourly runs (a self-hosted runner): send only at the first run after each of digest_times.
        tz = ZoneInfo(cfg["timezone"])
        slot = last_slot(now, parse_times(cfg["digest_times"]), tz)
        done = dates.to_datetime((state.meta if state else {}).get("digest_done"))
        if done and done >= slot:
            nxt = next_slot(now, parse_times(cfg["digest_times"]), tz)
            log(f"No digest due (last one {dates.format_short(dates.iso(done), tz, cfg['timezone_label'])}; "
                f"next after {nxt.strftime('%-I:%M %p')} {cfg['timezone_label']})")
            digest = False
    try:
        client = SheetClient.from_env(os.environ)
        hook = None if args.dry_run else _webhook(cfg, state)
        failed = 0
        if digest:
            result = notify_ratings(client, hook, cfg, now=now, log=log, person_hooks=_person_hooks(cfg),
                                    dry_run=args.dry_run)
            failed = result["failed"]
            if args.dry_run:
                log(f"\nDRY RUN: {result['people']} person(s), {result['jobs']} job(s) in {result['messages']} "
                    "message(s) would be sent; nothing sent or written")
                return 0
            log(f"Sent {result['people']} person(s) their new jobs: {result['jobs']} job(s) in {result['messages']} message(s)"
                + (f", {failed} failure(s) (retried next run)" if failed else ""))
            stats.record(client, "notify-ratings", {"people": result["people"], "jobs_sent": result["jobs"],
                                                    "messages": result["messages"], "failures": failed,
                                                    "sent_per_person": result["sent"]}, log=log)
        if not args.dry_run:
            if recap_due(now, cfg, stats.last_run(client, "recap")):
                log("\n----- weekly recap -----")
                rec = send_recaps(client, hook, cfg, now=now, log=log, person_hooks=_person_hooks(cfg))
                stats.record(client, "recap", {"people": rec["people"], "failures": rec["failed"]}, log=log)
            archive_old_rows(client, cfg["archive_after_days"], now, log=log)
    except NotifyError as e:
        log(str(e))
        return 2
    if state is not None:
        if digest and not failed:
            state.meta["digest_done"] = dates.iso(now)  # a failure leaves it due: the next hour retries
        if hook and hook.default_thread_id:
            state.meta["status_thread_id"] = hook.default_thread_id
        state.save(args.state)
    return 1 if failed else 0


def cmd_recap(args) -> int:
    cfg = load_config(args.config, args.profiles)
    try:
        client = SheetClient.from_env(os.environ)
        hook = None if args.dry_run else _webhook(cfg)
        rec = send_recaps(client, hook, cfg, log=log, person_hooks=_person_hooks(cfg), dry_run=args.dry_run)
    except NotifyError as e:
        log(str(e))
        return 2
    if not args.dry_run:
        stats.record(client, "recap", {"people": rec["people"], "failures": rec["failed"]}, log=log)
    log(f"Recap {'would go' if args.dry_run else 'sent'} to {rec['people']} person(s)")
    return 1 if rec["failed"] else 0


def cmd_discover(args) -> int:
    from . import discover as dz
    cfg = load_config(args.config, args.profiles)
    _, rows = dz.load_rows(args.csv)
    todo = dz.missing_rows(rows)
    if args.only:
        want = {w.strip().lower() for w in args.only.split(",")}
        todo = [r for r in todo if r["Company"].strip().lower() in want]
    todo = dz.shard(todo, args.shard)[: args.limit or None]
    log(f"Discovering boards for {len(todo)} compan{'y' if len(todo) == 1 else 'ies'}")
    http = make_http(cfg)
    deadline = time.monotonic() + args.minutes * 60 if args.minutes else None
    results = dz.Discoverer(http, cfg, log=log, crawl=not args.no_crawl, probe=not args.no_probe).run(
        todo, workers=args.workers, deadline=deadline)
    dz.save(results, args.out)
    for line in dz.summarize(results):
        log(line)
    log(f"Wrote {args.out}")
    return 0


def cmd_discover_apply(args) -> int:
    from . import discover as dz
    results = []
    for path in args.files:
        with open(path, encoding="utf-8") as f:
            results += json.load(f)
    dz.apply(results, args.csv, log=log)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(generate(args.csv))
    log(f"Regenerated {args.out}")
    return 0


def cmd_check(args) -> int:
    cfg, boards = _load(args)
    log(f"Checking {len(boards)} boards...")
    rows = check_boards(cfg, boards, make_http(cfg), log=log, keep_titles=bool(args.titles))
    if args.titles:
        with open(args.titles, "w", encoding="utf-8") as f:
            for r in rows:
                for title, loc in r.pop("titles", []):
                    f.write("\t".join((r["board"], (title or "").replace("\t", " ").replace("\n", " "),
                                       (loc or "").replace("\t", " ").replace("\n", " "))) + "\n")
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
    p.add_argument("--profiles", default="profiles.yaml")
    p.add_argument("--companies", default="companies.yaml")
    sub = p.add_subparsers(dest="cmd", required=True)
    only_help = "comma-separated globs on ats/board or platform names, e.g. 'greenhouse/*,lever'"

    sub.add_parser("validate", help="check the config files and describe each profile").set_defaults(func=cmd_validate)

    v = sub.add_parser("preview", help="show what your profiles would match right now (nothing sent, no state)")
    v.add_argument("--profile", help="only these profiles (comma-separated names)")
    v.add_argument("--limit", type=int, default=5, help="how many of the most recent matches to show (default 5)")
    v.add_argument("--only", help=only_help)
    v.add_argument("--show-payload", action="store_true", help="also print the Discord JSON payload")
    v.set_defaults(func=cmd_preview)

    sub.add_parser("test-webhook", help="send one sample alert to DISCORD_WEBHOOK_URL").set_defaults(func=cmd_test_webhook)

    r = sub.add_parser("run", help="fetch due boards and send notifications")
    r.add_argument("--dry-run", action="store_true", help="print notifications instead of sending; state is not saved")
    r.add_argument("--all-boards", action="store_true", help="fetch every board now, ignoring per-platform schedules")
    r.add_argument("--state", default=os.environ.get("JOBNOTI_STATE", "state/state.json"))
    r.add_argument("--only", help=only_help)
    r.add_argument("--show-payload", action="store_true", help="dry-run: also print the Discord JSON payload")
    r.set_defaults(func=cmd_run)

    sub.add_parser("setup-sheet", help="create the jobs sheet's tabs and header rows (needs GOOGLE_SERVICE_ACCOUNT_JSON, "
                   "JOB_SHEET_ID)").set_defaults(func=cmd_setup_sheet)
    n = sub.add_parser("notify-ratings", help="send each person on Discord their new jobs, best resume scores first")
    n.add_argument("--due-only", action="store_true",
                   help="send only if one of config.yaml digest_times passed since the last digest (needs --state)")
    n.add_argument("--state", help="state file recording the last digest (and the status thread)")
    n.add_argument("--dry-run", action="store_true", help="print each person's message; send and write nothing")
    n.set_defaults(func=cmd_notify_ratings)
    rc = sub.add_parser("recap", help="send each person their weekly recap now (best jobs of the last 7 days)")
    rc.add_argument("--dry-run", action="store_true", help="print the recaps; send and write nothing")
    rc.set_defaults(func=cmd_recap)

    st = sub.add_parser("stats", help="GitHub minutes this month, runs, postings found, jobs sent, score spread")
    st.add_argument("--days", type=int, default=7, help="period for the run and job numbers (default 7)")
    st.add_argument("--markdown", action="store_true", help="wrap in a code block (for the Actions summary)")
    st.set_defaults(func=cmd_stats)

    d = sub.add_parser("discover", help="find job boards for companies of the CSV that have none (open network needed)")
    d.add_argument("--csv", default="data/companies_master.csv")
    d.add_argument("--out", default="discover.json")
    d.add_argument("--shard", help="k/n: only every n-th company starting at k (parallel runs)")
    d.add_argument("--only", help="comma-separated company names")
    d.add_argument("--limit", type=int, default=0)
    d.add_argument("--workers", type=int, default=12)
    d.add_argument("--minutes", type=float, default=0, help="stop after this long (0 = no limit)")
    d.add_argument("--no-crawl", action="store_true")
    d.add_argument("--no-probe", action="store_true")
    d.set_defaults(func=cmd_discover)
    da = sub.add_parser("discover-apply", help="write verified boards from discover JSON files into the CSV and companies.yaml")
    da.add_argument("files", nargs="+")
    da.add_argument("--csv", default="data/companies_master.csv")
    da.add_argument("--out", default="companies.yaml")
    da.set_defaults(func=cmd_discover_apply)

    c = sub.add_parser("check", help="test every board and report dead or empty ones")
    c.add_argument("--only", help=only_help)
    c.add_argument("--companies", dest="check_companies", help="check this companies file instead (e.g. data/candidates.yaml)")
    c.add_argument("--report", help="also write the report to this file")
    c.add_argument("--json", help="also write per-board rows as JSON")
    c.add_argument("--titles", help="also write every posting's board, title and location (TSV)")
    c.set_defaults(func=cmd_check)

    g = sub.add_parser("gen-companies", help="regenerate companies.yaml from the CSV")
    g.add_argument("--csv", default="data/companies_master.csv")
    g.add_argument("--out", default="companies.yaml")
    g.set_defaults(func=cmd_gen)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as e:
        log(f"Configuration problem: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
