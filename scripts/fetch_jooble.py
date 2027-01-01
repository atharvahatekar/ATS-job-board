"""Fetch German jobs from the Jooble API and shape them like the Apify rows.

Jooble is a job search engine whose API is made for showing its jobs on other websites
(de.jooble.org/api/about), and it has confirmed that this board may do so. The free key
allows 100 requests a day. It is read from JOOBLE_API_KEY, a repository secret. Without
it this script writes an empty list and the run carries on.

What is different from the other sources:
  - Jooble gives only a short extract of each ad. enrich.py reads what it can from it
  - its date is "last updated", which an old ad can renew. data/jooble_seen.json keeps
    the first date of every id, and a role that another source already brought takes the
    earlier date, so a renewed ad does not come back as new
  - its links go through jooble.org
  - it repeats ads from many other boards, so thesis places, retraining courses, part-time
    jobs and ads that name no company are left out here

The title rules come from apify_input.json, the same ones every other source uses.
The key is part of the request URL, so no URL or error text is ever printed.

Usage: python scripts/fetch_jooble.py <apify_input.json> <jobs.json> <seen.json> <days> <out.json>
Standard library only, so the workflow needs no install step.
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from fetch_free import NOT_GERMANY, UA, drop_empty, iso, make_title_filter, warn

API = "https://de.jooble.org/api/"     # a key from de.jooble.org covers Germany only
PAGE_SIZE = 50
MAX_PAGES = 2
MAX_REQUESTS = 40      # of 100 a day, so two runs fit the same day
PAUSE = 1.5            # seconds between requests
KEEP_SEEN = 60         # days an id is remembered after it last came back

NOT_A_JOB = re.compile(r"\b(bachelorand\w*|masterand\w*|diplomand\w*|quereinst\w+|umschulung|"
                       r"weiterbildung|dual\w*\s+stud\w+)", re.I)
ANYWHERE = re.compile(r"^(deutschland|germany|home ?-?office|remote.*|bundesweit|deutschlandweit)$", re.I)
HOME = re.compile(r"^(home ?-?office|remote)", re.I)
STAMP = re.compile(r"(20\d\d-\d\d-\d\d)(?:[-T ]\d\d:\d\d[\d:.]*)?")
SUFFIX = {"gmbh", "ag", "se", "kg", "co", "mbh", "kgaa", "ev", "inc", "ltd", "the", "group",
          "germany", "deutschland"}


def clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", str(s or "")))).strip()


def when(s):
    try:
        return datetime.fromisoformat(str(s)[:19]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# The same idea of "same role" as the merge in refresh.yml.
def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"\([^)]*\)", " ", (s or "").lower())).strip()


def org_words(s):
    return [w for w in norm(s).split() if w not in SUFFIX]


def same_org(a, b):
    n = min(len(a), len(b))
    return n > 0 and (a[:2] == b[:2] or a[:n] == b[:n])


def first_date(job, title, org, seen, board):
    """The earliest date known for this role, which is not always the one Jooble gives."""
    dates = [when(job.get("updated"))]
    # Some feeds leave the original date in the text: "Smiths Detection GmbH_2026-08-07-10:41".
    dates += [when(d) for d in STAMP.findall(f"{title} {org}")]
    dates.append(when((seen.get(str(job.get("id"))) or [None])[0]))
    mine = org_words(org)
    dates += [when(d) for words, d in board.get(norm(title), []) if same_org(words, mine)]
    return min((d for d in dates if d), default=None)


def jb_row(job, title, org, posted):
    loc = clean(job.get("location"))
    parts = [p.strip() for p in loc.split(",") if p.strip()]
    city = "" if not parts or ANYWHERE.match(parts[0]) else parts[0]
    kind = clean(job.get("type")).lower()
    return drop_empty({
        "id": f"jb:{job['id']}",
        "title": STAMP.sub("", title).strip(" _-"),
        "organization": STAMP.sub("", org).strip(" _-"),
        "url": job["link"],
        "date_posted": iso(posted),
        "locations_derived": [f"{city}, Germany" if city else "Germany"],
        "cities_derived": [city] if city else None,
        "countries_derived": ["Germany"],
        "source": "jooble",
        "source_type": "jobboard",
        "ai_employment_type": ["FULL_TIME"] if "vollzeit" in kind else ["TEMPORARY"] if "tempor" in kind else None,
        "ai_work_arrangement": "Remote OK" if HOME.match(loc) else None,
        "salary": clean(job.get("salary")),
        "description": job.get("snippet"),
    })


def ask(key, keywords, page):
    body = json.dumps({"keywords": keywords, "location": "Deutschland", "page": str(page),
                       "ResultOnPage": PAGE_SIZE}).encode()
    req = urllib.request.Request(API + urllib.parse.quote(key, safe=""), data=body, headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def collect(key, queries):
    """-> {id: job}. Page 1 of every title first, so a run cut short has asked for them all."""
    jobs, used, failed, todo = {}, 0, [], queries
    for page in range(1, MAX_PAGES + 1):
        more = []
        for q in todo:
            if used >= MAX_REQUESTS:
                break
            if used:
                time.sleep(PAUSE)
            used += 1
            try:
                hits = ask(key, q, page).get("jobs") or []
            except urllib.error.HTTPError as e:
                if e.code == 403:
                    warn("jooble refused the key (HTTP 403). Check the JOOBLE_API_KEY secret")
                    return jobs
                if e.code == 429:
                    warn("jooble: the daily request limit is used up, the rest is skipped for this run")
                    return jobs
                failed.append(f"{q} (HTTP {e.code})")
                continue
            except Exception as e:      # type only, the message can hold the URL and so the key
                failed.append(f"{q} ({type(e).__name__})")
                continue
            if any(str(j.get("id")) not in jobs for j in hits) and len(hits) >= PAGE_SIZE:
                more.append(q)
            jobs.update({str(j["id"]): j for j in hits if j.get("id")})
        todo = more
    if failed:
        warn(f"jooble: {len(failed)} searches failed: {', '.join(failed)}")
    return jobs


def shape(jobs, key, cfg, board_rows, seen, days, now):
    """-> rows for the board. Updates `seen` in place."""
    title_ok = make_title_filter(cfg)
    board = {}
    for b in board_rows:
        if b.get("source") != "jooble":
            board.setdefault(norm(b.get("title")), []).append((org_words(b.get("organization")), b.get("date_posted")))
    rows, cutoff, today = [], now - timedelta(days=days), now.strftime("%Y-%m-%d")
    for job in jobs.values():
        title, org = clean(job.get("title")), clean(job.get("company"))
        kind = clean(job.get("type")).lower()
        if not (org and job.get("link") and title_ok(title)) or NOT_A_JOB.search(title):
            continue
        if "teilzeit" in kind and "vollzeit" not in kind:
            continue
        if NOT_GERMANY.search(clean(job.get("location"))) or NOT_GERMANY.search(title):
            continue
        if key in job["link"]:          # never publish the key, should a link ever carry it
            continue
        posted = first_date(job, title, org, seen, board)
        if not posted:
            continue
        seen[str(job["id"])] = [iso(posted), today]
        if posted >= cutoff:
            rows.append(jb_row(job, title, org, posted))
    oldest = (now - timedelta(days=KEEP_SEEN)).strftime("%Y-%m-%d")
    for i in [i for i, v in seen.items() if v[1] < oldest]:
        del seen[i]
    return rows


def load(path, empty):
    try:
        data = json.load(open(path, encoding="utf-8"))
        return data if isinstance(data, type(empty)) else empty
    except (FileNotFoundError, ValueError):
        return empty


def main():
    cfg_path, jobs_path, seen_path, days, out = sys.argv[1:6]
    key = os.environ.get("JOOBLE_API_KEY", "").strip()
    rows = []
    if not key:
        print("Jooble not set up, skipped. It needs the JOOBLE_API_KEY secret.")
    else:
        try:
            cfg = json.load(open(cfg_path, encoding="utf-8"))
            queries = sorted({t[:-2] if t.endswith(":*") else t for t in cfg.get("titleSearch", [])})
            jobs, seen = collect(key, queries), load(seen_path, {})
            rows = shape(jobs, key, cfg, load(jobs_path, []), seen, int(days), datetime.now(timezone.utc))
            with open(seen_path, "w", encoding="utf-8") as f:
                json.dump(seen, f, indent=0, sort_keys=True)
            print(f"jooble: {len(jobs)} jobs read, {len(rows)} kept")
        except Exception as e:   # one source down must not cost the day's other rows
            warn(f"jooble fetch failed, skipped for this run: {type(e).__name__}")
            rows = []
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
