"""Try the Jooble API and report what it would add. Changes nothing on the board.

Run by hand from the Actions tab (.github/workflows/test-jooble.yml). It asks Jooble for
German jobs under each title in apify_input.json, compares them with data/jobs.json, and
prints a report that answers:
  - does the key work, and how many jobs come back per request
  - how many pass the title rules, and how many are not on the board yet
  - is Jooble's "updated" date close to the real posting date. Jobs already on the board
    have a known date, so the two can be compared
  - how long the extracts are, and who the jobs come from
  - do companies whose own career site refuses us turn up

The key is part of the request URL, so no URL is ever printed.

Usage: JOOBLE_API_KEY=... python scripts/test_jooble.py apify_input.json data/jobs.json
"""
import html
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone

from digest import AGENCY_ORG
from fetch_free import UA, make_title_filter

API = "https://de.jooble.org/api/"     # a key from de.jooble.org covers Germany only
PAGE_SIZE = 50
MAX_REQUESTS = 40                      # of the 100 a day, so a second try fits the same day
PAUSE = 1.5
WINDOW_DAYS = 14

# Their Workday sites have refused every recent run.
BLOCKED = ["Bayer", "Zeiss", "CompuGroup", "DATEV", "Evotec", "Fresenius", "Hellmann", "ING",
           "Miele", "Mister Spex", "Nexperia", "Rhenus", "Sartorius", "Valeo"]

SUFFIX = {"gmbh", "ag", "se", "kg", "co", "mbh", "kgaa", "ev", "inc", "ltd", "the", "group",
          "germany", "deutschland"}


def clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", str(s or "")))).strip()


# The same idea of "same job" as the merge in refresh.yml.
def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"\([^)]*\)", " ", (s or "").lower())).strip()


def org_words(s):
    return [w for w in norm(s).split() if w not in SUFFIX]


def same_org(a, b):
    a, b = org_words(a), org_words(b)
    n = min(len(a), len(b))
    return n > 0 and (a[:2] == b[:2] or a[:n] == b[:n])


def when(s):
    try:
        return datetime.fromisoformat(str(s)[:19]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def ask(key, keywords, page):
    body = json.dumps({"keywords": keywords, "location": "Deutschland", "page": str(page),
                       "ResultOnPage": PAGE_SIZE}).encode()
    req = urllib.request.Request(API + urllib.parse.quote(key, safe=""), data=body, headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def collect(key, queries):
    """-> ({id: job}, [(query, total, returned)], requests, problem)"""
    jobs, stats, used = {}, {q: [0, 0] for q in queries}, 0
    todo = queries
    for page in (1, 2, 3):
        more = []
        for q in todo:
            if used >= MAX_REQUESTS:
                return jobs, stats, used, ""
            if used:
                time.sleep(PAUSE)
            used += 1
            try:
                data = ask(key, q, page)
            except urllib.error.HTTPError as e:
                why = {403: "the key was refused, or requests from GitHub's servers are",
                       429: "the daily request limit is used up"}.get(e.code, "unexpected answer")
                return jobs, stats, used, f"Jooble answered HTTP {e.code}: {why}."
            except Exception as e:      # type only, the message can hold the URL and so the key
                return jobs, stats, used, f"Request failed: {type(e).__name__}."
            hits = data.get("jobs") or []
            stats[q][0] = data.get("totalCount") or 0
            stats[q][1] += len(hits)
            new = [j for j in hits if str(j.get("id")) not in jobs]
            jobs.update({str(j.get("id")): j for j in hits})
            # A page that only repeats known jobs means paging brings nothing more.
            if new and stats[q][1] < stats[q][0]:
                more.append(q)
        todo = more
    return jobs, stats, used, ""


def report(jobs, stats, used, problem, title_ok, board, now):
    out = ["## Jooble test", "", "Nothing on the board was changed.", ""]
    if problem:
        out += [f"**Stopped early. {problem}**", ""]
    if not jobs:
        return out + ["No jobs came back."]

    rows = []
    for j in jobs.values():
        t, org = clean(j.get("title")), clean(j.get("company"))
        if not title_ok(t):
            continue
        twin = next((b for b in board if norm(b.get("title")) == norm(t)
                     and same_org(b.get("organization"), org)), None)
        rows.append({"title": t, "org": org, "place": clean(j.get("location")), "at": when(j.get("updated")),
                     "twin": twin, "snippet": len(clean(j.get("snippet"))), "salary": bool(clean(j.get("salary"))),
                     "source": clean(j.get("source")), "type": clean(j.get("type")), "link": j.get("link") or ""})
    # One job listed for several cities counts once.
    unique = {}
    for r in rows:
        unique.setdefault((norm(r["org"]), norm(r["title"])), r)
    rows = list(unique.values())
    days = lambda r: (now - r["at"]).total_seconds() / 86400 if r["at"] else None
    recent = [r for r in rows if r["at"] and days(r) <= WINDOW_DAYS]
    fresh = [r for r in recent if not r["twin"]]
    agency = [r for r in fresh if AGENCY_ORG.search(r["org"])]
    usable = [r for r in fresh if r["org"] and r not in agency]

    out += ["| | |", "|---|--:|",
            f"| Requests used | {used} |",
            f"| Jobs returned | {len(jobs)} |",
            f"| Pass the title rules, each job once | {len(rows)} |",
            f"| of those, updated in the last {WINDOW_DAYS} days | {len(recent)} |",
            f"| of those, already on the board | {len(recent) - len(fresh)} |",
            f"| of those, not on the board | **{len(fresh)}** |",
            f"| of those, with a company name and not an agency | **{len(usable)}** |", ""]

    if rows:
        ages = Counter("no date" if r["at"] is None else "0-2 days" if days(r) <= 2 else "3-7 days" if days(r) <= 7
                       else "8-14 days" if days(r) <= 14 else "older" for r in rows)
        out += ["### How old (Jooble's \"updated\" date)", "",
                ", ".join(f"{k}: {ages[k]}" for k in ("0-2 days", "3-7 days", "8-14 days", "older", "no date") if ages[k]), ""]
        gaps = [(r["at"] - when(r["twin"].get("date_posted"))).total_seconds() / 86400 for r in rows
                if r["twin"] and r["at"] and when(r["twin"].get("date_posted"))]
        out += ["### Can the date be trusted", "",
                f"{len(gaps)} jobs are on the board too. Jooble's date is a median of "
                f"{statistics.median(gaps):.1f} days later than the posting date, at most {max(gaps):.1f}." if gaps
                else "No job is on the board too, so the dates cannot be compared.", ""]
        out += ["### What each job carries", "",
                f"- Extract length: median {statistics.median(r['snippet'] for r in rows):.0f} characters",
                f"- With a salary: {sum(r['salary'] for r in rows)} of {len(rows)}",
                f"- Without a company name: {sum(not r['org'] for r in rows)}",
                f"- Job type: {', '.join(f'{k or chr(45)} ({n})' for k, n in Counter(r['type'] for r in rows).most_common(6))}",
                f"- Links go to: {', '.join(f'{k} ({n})' for k, n in Counter(urllib.parse.urlparse(r['link']).netloc for r in rows).most_common(4))}",
                f"- Jooble got them from: {', '.join(f'{k or chr(45)} ({n})' for k, n in Counter(r['source'] for r in rows).most_common(12))}", ""]

    found = {}
    for r in rows:
        for b in BLOCKED:
            if norm(b).split() == norm(r["org"]).split()[:len(norm(b).split())] or (
                    len(b) > 4 and re.search(rf"\b{norm(b)}\b", norm(r["org"]))):
                found.setdefault(b, []).append(r["title"])
    out += ["### Companies whose career site refuses us", ""]
    out += [f"- {b}: {len(t)} ({'; '.join(t[:3])})" for b, t in found.items()] or ["None of them turned up."]
    out += ["", "### Not on the board yet, newest first (up to 40)", ""]
    for r in sorted(usable, key=lambda r: r["at"], reverse=True)[:40]:
        out.append(f"- {r['at']:%d %b} · {r['title']} · {r['org']} · {r['place']}")
    out += ["", "### Per search", "", "| Search | Jooble total | Read |", "|---|--:|--:|"]
    out += [f"| {q} | {a} | {b} |" for q, (a, b) in stats.items()]
    return out


def main():
    key = os.environ.get("JOOBLE_API_KEY", "").strip()
    if not key:
        sys.exit("::error::The JOOBLE_API_KEY secret is missing or empty.")
    cfg = json.load(open(sys.argv[1], encoding="utf-8"))
    board = json.load(open(sys.argv[2], encoding="utf-8"))
    queries = sorted({t[:-2] if t.endswith(":*") else t for t in cfg.get("titleSearch", [])})
    jobs, stats, used, problem = collect(key, queries)
    text = "\n".join(report(jobs, stats, used, problem, make_title_filter(cfg), board, datetime.now(timezone.utc)))
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text + "\n")
    if problem and not jobs:
        sys.exit(f"::error::{problem}")


if __name__ == "__main__":
    main()
