#!/usr/bin/env python
"""Job finder: searches job boards for postings that fit Darrian's experience.

QUICK START (from the project folder, in Git Bash):
    python job_finder/find_jobs.py
        Shows a menu: search for jobs, save one for /apply, add API keys, add a company.

ALL COMMANDS:
    python job_finder/find_jobs.py search [--show-seen] [--no-open]
        Search every source, score each job, and write
        Data/Job_Matches/matches_<date>.xlsx (tabs: Strong, Long shots).
    python job_finder/find_jobs.py pick [NUMBER]
        Save job NUMBER from the latest search to Data/Job_Descriptions/ so /apply can use it.
    python job_finder/find_jobs.py keys
        Add the free USAJobs and Adzuna API keys (saved in Data/job_finder_keys.toml).
    python job_finder/find_jobs.py add-company ["Company name"]
        Look a company up on Greenhouse, Lever and Ashby and add it to companies.toml.

What counts as a match is set in job_finder/profile.toml; where and what to search,
in job_finder/settings.toml; which company boards, in job_finder/companies.toml.
"""

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "generator"))

import scoring  # noqa: E402
import sources  # noqa: E402
from jobgen import ask, read_pasted_text, slug, unique  # noqa: E402

DATA = ROOT / "Data"
OUT_DIR = DATA / "Job_Matches"
SEEN_FILE = OUT_DIR / "seen_jobs.json"
KEYS_FILE = DATA / "job_finder_keys.toml"
TRACKER = DATA / "Applied_Jobs.xlsx"
JOBS_DIR = DATA / "Job_Descriptions"


def load_toml(path):
    with open(path, "rb") as f:
        return tomllib.load(f)


def load_keys():
    keys = load_toml(KEYS_FILE) if KEYS_FILE.exists() else {}
    env = {"usajobs_key": "USAJOBS_API_KEY", "usajobs_email": "USAJOBS_EMAIL",
           "adzuna_app_id": "ADZUNA_APP_ID", "adzuna_app_key": "ADZUNA_APP_KEY"}
    return {k: os.environ.get(v) or keys.get(k, "") for k, v in env.items()}


# ---------------------------------------------------------------- search

def build_tasks(settings, keys):
    """List of (label, function, args) for every fetch this search will make."""
    src = settings["sources"]
    days = settings["filters"].get("max_days_old", 30)
    tasks, notes = [], []
    if src.get("companies", True):
        companies = load_toml(HERE / "companies.toml")
        for group in companies.values():
            for name, spec in group.items():
                board, _, board_slug = spec.partition(":")
                if board in sources.BOARDS:
                    tasks.append((name, sources.BOARDS[board], (name, board_slug)))
    for feed, flag in (("Science Careers", "science_careers"), ("Nature Careers", "nature_careers")):
        if src.get(flag, True):
            for q in settings["search"]["rss_queries"]:
                tasks.append((f"{feed}: {q}", sources.rss, (feed, q)))
    if src.get("zintellect", True):
        tasks.append(("Zintellect", sources.zintellect, (settings["search"]["queries"],)))
    if src.get("usajobs", True):
        if keys["usajobs_key"] and keys["usajobs_email"]:
            for q in settings["search"]["queries"]:
                tasks.append((f"USAJobs: {q}", sources.usajobs, (q, keys["usajobs_key"], keys["usajobs_email"], days)))
        else:
            notes.append("USAJobs skipped: no API key yet (run: python job_finder/find_jobs.py keys)")
    if src.get("adzuna", True):
        if keys["adzuna_app_id"] and keys["adzuna_app_key"]:
            for q in settings["search"]["queries"]:
                tasks.append((f"Adzuna: {q}", sources.adzuna, (q, keys["adzuna_app_id"], keys["adzuna_app_key"], days)))
        else:
            notes.append("Adzuna skipped: no API key yet (run: python job_finder/find_jobs.py keys)")
    return tasks, notes


def fetch_all(tasks):
    jobs, failures = [], []
    done = 0
    with cf.ThreadPoolExecutor(max_workers=12) as ex:
        futures = {ex.submit(fn, *args): label for label, fn, args in tasks}
        for fut in cf.as_completed(futures):
            done += 1
            label = futures[fut]
            try:
                jobs.extend(fut.result())
            except sources.SourceError as e:
                failures.append(f"{label}: {e}")
            except Exception as e:  # one bad feed should not stop the search
                failures.append(f"{label}: {type(e).__name__}: {e}")
            print(f"\r  Searching... {done}/{len(tasks)} sources", end="", flush=True)
    print()
    return jobs, failures


def filter_and_score(jobs, settings, profile, applied, seen):
    f = settings["filters"]
    excluded = {s.lower() for s in f.get("excluded_states", [])}
    cutoff = (dt.date.today() - dt.timedelta(days=f.get("max_days_old", 30))).isoformat()
    today = dt.date.today().isoformat()
    counts = dict(not_us=0, excluded_state=0, senior=0, skipped_title=0, old=0, applied=0, seen=0, low_score=0, duplicate=0)
    best = {}
    for job in jobs:
        if not job["title"]:
            continue
        is_us, states = scoring.places(job)
        if f.get("country", "US") == "US" and is_us is False:
            counts["not_us"] += 1
            continue
        if states and all(s.lower() in excluded for s in states) and job["work_type"] != "Remote":
            counts["excluded_state"] += 1
            continue
        if f.get("skip_senior", True) and scoring.is_senior(job["title"]):
            counts["senior"] += 1
            continue
        if scoring.has_skip_word(job["title"], f.get("skip_titles", [])):
            counts["skipped_title"] += 1
            continue
        # A job still listed on a company's own board or on Zintellect is still open, however old.
        if job["posted"] and job["posted"] < cutoff and \
                job["source"] not in ("Greenhouse", "Lever", "Ashby", "Zintellect"):
            counts["old"] += 1
            continue
        if applied.contains(job):
            counts["applied"] += 1
            continue
        job["seen_key"] = job["url"] or scoring.dedupe_key(job)
        first_seen = seen.get(job["seen_key"])
        if first_seen and first_seen < today and not f.get("show_seen", False):
            counts["seen"] += 1
            continue
        job["new"] = not first_seen or first_seen == today
        if is_us is None and not job["location"]:
            job["location"] = "(not given)"
        scoring.score(job, profile)
        if job["score"] < settings["scores"]["long_shot"]:
            counts["low_score"] += 1
            continue
        key = scoring.dedupe_key(job)
        prev = best.get(key)
        if prev:
            counts["duplicate"] += 1
            # keep the copy with the full posting, then the higher score
            if (job["full_text"], job["score"]) <= (prev["full_text"], prev["score"]):
                continue
        best[key] = job
    return list(best.values()), counts


def split_tabs(jobs, settings):
    strong_cut = settings["scores"]["strong"]
    strong = [j for j in jobs if j["score"] >= strong_cut and not j["long_shot_kind"]]
    long_shots = [j for j in jobs if j not in strong]
    strong.sort(key=lambda j: -j["score"])
    long_shots.sort(key=lambda j: -j["score"])
    n = 1
    for j in strong + long_shots:
        j["num"] = n
        n += 1
    return strong, long_shots


COLUMNS = [("#", 5), ("Score", 7), ("Company", 24), ("Role", 44), ("Location", 26), ("Work type", 10),
           ("Salary", 24), ("Posted", 11), ("Matched skills", 48), ("Gaps", 30), ("Link", 14),
           ("Source", 15), ("New", 6)]


def write_excel(path, strong, long_shots, summary_lines):
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    head_fill = PatternFill("solid", fgColor="DDEBF7")
    for name, rows in (("Strong", strong), ("Long shots", long_shots)):
        ws = wb.create_sheet(name)
        ws.append([c for c, _ in COLUMNS])
        for i, (_, width) in enumerate(COLUMNS, start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = width
            cell = ws.cell(1, i)
            cell.font = Font(bold=True)
            cell.fill = head_fill
        for j in rows:
            ws.append([j["num"], j["score"], j["company"], j["title"], j["location"], j["work_type"],
                       j["salary"] or "not listed", j["posted"], ", ".join(j["matched"]),
                       ", ".join(j["gaps"]), "Open posting", j["source"], "yes" if j.get("new") else ""])
            link = ws.cell(ws.max_row, 11)
            if j["url"]:
                link.hyperlink = j["url"]
                link.font = Font(color="0563C1", underline="single")
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
        ws.freeze_panes = "C2"
        ws.auto_filter.ref = ws.dimensions
    info = wb.create_sheet("About this search")
    for line in summary_lines:
        info.append([line])
    info.column_dimensions["A"].width = 110
    wb.save(path)


def cmd_search(args):
    settings = load_toml(HERE / "settings.toml")
    if args.show_seen:
        settings["filters"]["show_seen"] = True
    profile = scoring.Profile(load_toml(HERE / "profile.toml"))
    keys = load_keys()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    tasks, notes = build_tasks(settings, keys)
    print(f"Searching {len(tasks)} sources...")
    raw, failures = fetch_all(tasks)
    applied = scoring.AppliedList(TRACKER)
    seen = json.loads(SEEN_FILE.read_text(encoding="utf-8")) if SEEN_FILE.exists() else {}
    jobs, counts = filter_and_score(raw, settings, profile, applied, seen)
    strong, long_shots = split_tabs(jobs, settings)

    today = dt.date.today().isoformat()
    summary = [
        f"Search run {dt.datetime.now():%Y-%m-%d %H:%M}",
        f"{len(raw)} postings found; {len(strong)} strong matches and {len(long_shots)} long shots kept.",
        f"Left out: {counts['not_us']} outside the US, {counts['excluded_state']} in excluded states, "
        f"{counts['senior']} senior titles, {counts['skipped_title']} faculty or other skipped titles, "
        f"{counts['old']} older than {settings['filters'].get('max_days_old')} days, "
        f"{counts['applied']} already in Applied_Jobs.xlsx, {counts['seen']} shown in an earlier search, "
        f"{counts['low_score']} scored under {settings['scores']['long_shot']}, {counts['duplicate']} duplicates.",
    ] + notes + ([applied.warning] if applied.warning else []) + \
        ([f"{len(failures)} sources could not be read:"] + [f"  {x}" for x in sorted(failures)] if failures else [])

    xlsx = unique(OUT_DIR / f"matches_{today}.xlsx")
    write_excel(xlsx, strong, long_shots, summary)
    saved = [{k: (sorted(v) if isinstance(v, set) else v) for k, v in j.items()} for j in strong + long_shots]
    (OUT_DIR / f"{xlsx.stem}.json").write_text(json.dumps(saved, indent=1, ensure_ascii=False), encoding="utf-8")
    for j in strong + long_shots:
        seen.setdefault(j["seen_key"], today)
    SEEN_FILE.write_text(json.dumps(seen, indent=0, sort_keys=True), encoding="utf-8")

    print()
    for line in summary[1:3] + notes + ([applied.warning] if applied.warning else []):
        print(line)
    if failures:
        print(f"{len(failures)} sources could not be read (listed on the 'About this search' tab).")
    for name, rows in (("STRONG MATCHES", strong), ("LONG SHOTS", long_shots)):
        print(f"\n{name} (top {min(10, len(rows))} of {len(rows)})")
        for j in rows[:10]:
            print(f"  {j['num']:>3}. [{j['score']}] {j['title']} - {j['company']}"
                  f" | {j['location'] or '?'}{' | ' + j['work_type'] if j['work_type'] else ''}"
                  f" | {j['salary'] or 'salary not listed'}")
    rel = xlsx.relative_to(ROOT).as_posix()
    print(f"\nFull list: {rel}")
    print("To make a resume for one, run:  python job_finder/find_jobs.py pick <number>")
    if not args.no_open and hasattr(os, "startfile"):
        try:
            os.startfile(xlsx)
        except OSError:
            pass


# ---------------------------------------------------------------- pick

def latest_matches():
    files = sorted(OUT_DIR.glob("matches_*.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        sys.exit("No search results yet. Run: python job_finder/find_jobs.py search")
    return files[-1], json.loads(files[-1].read_text(encoding="utf-8"))


def cmd_pick(args):
    path, jobs = latest_matches()
    by_num = {j["num"]: j for j in jobs}
    num = args.number
    if num is None:
        print(f"Latest search: {path.stem}")
        num = int(ask("Job number (the # column)"))
    job = by_num.get(num)
    if not job:
        sys.exit(f"No job #{num} in {path.name} (it has #1 to #{len(jobs)}).")
    print(f"\n#{num}: {job['title']} - {job['company']}\n{job['url']}")

    text = job["description"]
    if args.text_file:
        text = Path(args.text_file).read_text(encoding="utf-8").strip()
    elif not job["full_text"] and not args.keep_summary:
        print(f"\n{job['source']} only gives a short summary of this posting, which is not enough for /apply.")
        print("Open the link above, copy the whole posting, and paste it here.")
        print("(Or type N to keep the summary and paste it into Notepad later.)")
        pasted = read_pasted_text()
        if pasted:
            text = pasted

    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    out = unique(JOBS_DIR / f"{slug(job['company'])[:40]}_{slug(job['title'])[:60]}.txt")
    extra = [f"Location: {job['location']}" + (f" ({job['work_type']})" if job["work_type"] else ""),
             f"Salary: {job['salary'] or 'not listed'}", f"Match score: {job['score']}"]
    out.write_text(
        f"Company: {job['company']}\nRole: {job['title']}\nLink: {job['url']}\n" + "\n".join(extra) +
        "\n----- paste the job description below this line -----\n\n" + text + "\n", encoding="utf-8")
    rel = out.relative_to(ROOT).as_posix()
    print(f"\nSaved {rel}\n\nNext, in Claude Code run:\n\n    /apply {rel}\n")


# ---------------------------------------------------------------- keys

def cmd_keys(args):
    current = load_keys()
    print("Two sources need a free API key. Both take a minute to sign up for.\n")
    print("USAJobs (federal jobs: USDA, NIH, FDA, CDC...)")
    print("  Request a key at https://developer.usajobs.gov/apirequest/ . It is emailed to you.")
    print("Adzuna (collects postings from many US job sites)")
    print("  Sign up at https://developer.adzuna.com/signup . Your App ID and App Key are on the dashboard.\n")
    print("Press Enter to keep a value as it is (or to skip it for now).\n")
    new = {
        "usajobs_email": ask("Email you used for the USAJobs key", default=current["usajobs_email"] or None, required=False),
        "usajobs_key": ask("USAJobs API key", default=current["usajobs_key"] or None, required=False),
        "adzuna_app_id": ask("Adzuna App ID", default=current["adzuna_app_id"] or None, required=False),
        "adzuna_app_key": ask("Adzuna App Key", default=current["adzuna_app_key"] or None, required=False),
    }
    KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# API keys for job_finder. Kept in Data/ so they are never committed."]
    lines += [f'{k} = {json.dumps(v)}' for k, v in new.items()]
    KEYS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nSaved {KEYS_FILE.relative_to(ROOT).as_posix()}")


# ---------------------------------------------------------------- add-company

def cmd_add_company(args):
    name = args.name or ask("Company name")
    guesses = []
    for g in (args.slug, re.sub(r"[^a-z0-9]", "", name.lower()),
              re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"),
              re.sub(r"[^a-z0-9]", "", re.sub(r"\b(inc|llc|corp|co|ltd|the)\b", "", name.lower()))):
        if g and g not in guesses:
            guesses.append(g)
    found = []
    for g in guesses:
        print(f"  Looking for '{g}'...")
        found += [(g, *f) for f in sources.probe_boards(g)]
    if not found:
        print(f"\n{name} was not found on Greenhouse, Lever or Ashby under {', '.join(guesses)}.")
        print("Open the company's careers page: if the job links go to boards.greenhouse.io/<slug>,")
        print("jobs.lever.co/<slug> or jobs.ashbyhq.com/<slug>, run this again with --slug <slug>.")
        print("Otherwise the Adzuna search will still pick up its postings.")
        return
    print()
    for i, (g, board, board_name, count, sample) in enumerate(found, start=1):
        print(f"  {i}. {board}:{g}  {board_name}  {count} jobs, e.g. {'; '.join(sample) or '(none open now)'}")
    choice = ask("Which one is the right company? Type its number", required=False)
    if not choice.isdigit() or not 1 <= int(choice) <= len(found):
        print("Nothing added.")
        return
    g, board = found[int(choice) - 1][:2]
    path = HERE / "companies.toml"
    existing = path.read_text(encoding="utf-8")
    if f'"{board}:{g}"' in existing:
        print(f"{board}:{g} is already in companies.toml.")
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"{json.dumps(name)} = \"{board}:{g}\"\n")
    print(f"Added {name} ({board}:{g}) to job_finder/companies.toml.")


# ---------------------------------------------------------------- menu

def cmd_menu(args):
    print("Job finder\n")
    print("  1. Search for new jobs")
    print("  2. Save a job from the last search so /apply can use it")
    print("  3. Add API keys (USAJobs, Adzuna)")
    print("  4. Add a company to the watch list")
    choice = ask("\nPick 1-4", default="1")
    ns = argparse.Namespace(show_seen=False, no_open=False, number=None, text_file=None,
                            keep_summary=False, name=None, slug=None)
    {"1": cmd_search, "2": cmd_pick, "3": cmd_keys, "4": cmd_add_company}.get(choice, cmd_search)(ns)


def main():
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", metavar="command")

    s = sub.add_parser("search", help="search all sources and write the matches spreadsheet")
    s.add_argument("--show-seen", action="store_true", help="also show jobs listed in earlier searches")
    s.add_argument("--no-open", action="store_true", help="do not open the spreadsheet when done")
    s.set_defaults(func=cmd_search)

    p = sub.add_parser("pick", help="save a job from the latest search for /apply")
    p.add_argument("number", nargs="?", type=int)
    p.add_argument("--text-file", help="use the full posting saved in this file")
    p.add_argument("--keep-summary", action="store_true", help="do not ask for the full posting")
    p.set_defaults(func=cmd_pick)

    k = sub.add_parser("keys", help="add the USAJobs and Adzuna API keys")
    k.set_defaults(func=cmd_keys)

    a = sub.add_parser("add-company", help="add a company's job board to companies.toml")
    a.add_argument("name", nargs="?")
    a.add_argument("--slug", help="the board name from the company's job links")
    a.set_defaults(func=cmd_add_company)

    args = ap.parse_args()
    (getattr(args, "func", None) or cmd_menu)(args)


if __name__ == "__main__":
    main()
