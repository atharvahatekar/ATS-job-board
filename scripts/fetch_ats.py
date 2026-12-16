"""Fetch jobs straight from company career feeds and shape them like the Apify rows.

Many employers post their openings on a hosted applicant tracking system with a
free public job feed. data/companies.json lists the ones worth following, each as
{"name", "ats", "slug"}. Six services are read:

  greenhouse       boards-api.greenhouse.io/v1/boards/<slug>/jobs
  ashby            api.ashbyhq.com/posting-api/job-board/<slug>
  lever            api.lever.co/v0/postings/<slug>   (or the EU host)
  personio         <slug>.jobs.personio.de/xml
  smartrecruiters  api.smartrecruiters.com/v1/companies/<slug>/postings
  recruitee        <slug>.recruitee.com/api/offers/, or <slug>/api/offers/ when
                   the slug is the company's own careers domain
  gem              api.gem.com/job_board/v0/<slug>/job_posts/
  workday          <host>/wday/cxs/<tenant>/<site>/jobs, with "slug" written as
                   "<tenant>.wdN.myworkdayjobs.com/<site>" from the careers URL,
                   or "wdN.myworkdaysite.com/<tenant>/<site>" for that host

Only roles in Germany that pass the title rules in apify_input.json are kept, the
same rules the other sources use. These feeds list every open role, however old,
so a row is kept while it is younger than the board window and the merge drops
repeats by id. A company whose feed fails is a warning, never a failed run.

To follow another company, find its feed (the careers page usually links to one
of the hosts above) and add a line to data/companies.json.

Usage: python scripts/fetch_ats.py <companies.json> <apify_input.json> <days> <out.json>
Standard library only, so the workflow needs no install step.
"""
import concurrent.futures as cf
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from fetch_free import NOT_GERMANY, UA, drop_empty, get_json, iso, make_title_filter, warn

WORKERS = 6
WORKDAY_PAGE = 20      # the most a Workday search returns per request
WORKDAY_LIST_PAGES = 15  # at most, per site. Paging stops once jobs leave the window
WORKDAY_PAUSE = 3.0    # seconds between Workday requests. All sites share one host
WORKDAY_COOLDOWN = 20  # seconds to wait after a site answers "too many requests"
WINDOW_DAYS = 14       # the run's window, set in main()

# A location counts as Germany when it names the country or one of these cities.
# German spellings are kept as written; enrich.py maps them to one name per city.
DE_CITIES = (
    "berlin|hamburg|munich|münchen|muenchen|cologne|köln|koeln|frankfurt|stuttgart|"
    "düsseldorf|duesseldorf|dusseldorf|leipzig|dresden|nuremberg|nürnberg|nuernberg|"
    "hanover|hannover|bremen|essen|dortmund|bonn|karlsruhe|heidelberg|mannheim|"
    "potsdam|aachen|freiburg|augsburg|regensburg|ulm|darmstadt|wiesbaden|mainz|kiel|"
    "münster|muenster|erlangen|jena|walldorf|ingolstadt|wolfsburg|braunschweig|"
    "oberursel|eschborn|rostock|bielefeld|bochum|duisburg|würzburg|wuerzburg|"
    "göttingen|goettingen|kassel|magdeburg|chemnitz|lübeck|luebeck|paderborn|"
    "osnabrück|osnabrueck|saarbrücken|saarbruecken|leonberg|bamberg|alsfeld|"
    "altenburg|garching|unterföhring|unterfoehring|ismaning|oldenburg|tübingen|tuebingen")
CITY_RE = re.compile(rf"\b({DE_CITIES})\b", re.I)
DE_RE = re.compile(rf"\b(germany|deutschland|{DE_CITIES})\b|\bDE\b", re.I)
GENERIC_RE = re.compile(r"^\s*(remote|hybrid|multiple|various|flexible|anywhere|europe|emea|"
                        r"dach|eu)\b", re.I)
REMOTE_RE = re.compile(r"\b(remote|home ?office|anywhere)\b", re.I)


def german_places(texts):
    """The German entries among a role's location strings, and their cities."""
    locs, cities = [], []
    for t in texts:
        t = (t or "").strip()
        if not t or not DE_RE.search(t):
            continue
        found = [m.group(1) for m in CITY_RE.finditer(t)]
        city = found[0].title() if found else ""
        if city and city not in cities:
            cities.append(city)
        loc = ", ".join(x for x in (city, "Germany") if x)
        if loc not in locs:
            locs.append(loc)
    # "Germany" on its own adds nothing once a city is known ("Hamburg" plus "Germany").
    if len(locs) > 1 and "Germany" in locs:
        locs.remove("Germany")
    return locs, cities


def ts(value):
    """Epoch seconds from an ISO string or epoch milliseconds, or None."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return value / 1000
    s = str(value).strip().replace(" UTC", "+00:00").replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        try:
            d = datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def emp_type(text):
    t = (text or "").lower().replace("_", "").replace("-", "").replace(" ", "")
    if "full" in t or "vollzeit" in t or "permanent" in t:
        return ["FULL_TIME"]
    if "part" in t or "teilzeit" in t:
        return ["PART_TIME"]
    if "intern" in t or "praktik" in t:
        return ["INTERN"]
    if "contract" in t or "temporary" in t or "freelance" in t:
        return ["CONTRACTOR"]
    return None


def row(co, job_id, title, url, posted, locs, cities, desc, remote=False, emp=None,
        salary=None):
    r = {
        "id": f"{co['ats']}:{co['slug']}:{job_id}",
        "title": (title or "").strip(),
        "organization": co["name"],
        "url": url,
        "date_posted": iso(datetime.fromtimestamp(posted, timezone.utc)),
        "locations_derived": locs,
        "cities_derived": cities,
        "countries_derived": ["Germany"],
        "source": co["ats"],
        "source_type": "ats-feed",
        "ai_employment_type": emp,
        "ai_work_arrangement": "Remote OK" if remote else None,
        "description": desc,
    }
    if salary:
        r.update(salary)
    return drop_empty(r)


def salary_fields(lo, hi, currency, interval):
    if not (lo or hi) or not currency:
        return None
    i = (interval or "").lower()
    unit = "hour" if "hour" in i else "month" if "month" in i else "year"
    return {"ai_salary_currency": currency, "ai_salary_min_value": lo,
            "ai_salary_max_value": hi, "ai_salary_unit_text": unit}


# ---- one reader per service. Each yields rows already filtered ------------------
def greenhouse(co, keep):
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{co['slug']}/jobs?content=true")
    for j in data.get("jobs") or []:
        main = (j.get("location") or {}).get("name", "")
        posted = ts(j.get("first_published") or j.get("updated_at"))
        if not keep(j.get("title"), posted):
            continue
        # The main location decides. The office list is only read when it names no
        # place ("Remote", "Multiple locations"), because companies attach their
        # German office to roles that are hired in other countries.
        where = [main]
        if not DE_RE.search(main) and (not main or GENERIC_RE.match(main)):
            where += [o.get("location") or o.get("name") or "" for o in j.get("offices") or []]
        locs, cities = german_places(where)
        if locs:
            yield row(co, j["id"], j.get("title"), j.get("absolute_url"), posted, locs, cities,
                      html.unescape(j.get("content") or ""),
                      remote=bool(REMOTE_RE.search(where[0])))


def ashby(co, keep):
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{co['slug']}"
                    "?includeCompensation=true")
    for j in data.get("jobs") or []:
        if j.get("isListed") is False:
            continue
        posted = ts(j.get("publishedAt"))
        if not keep(j.get("title"), posted):
            continue
        where = [j.get("location") or ""]
        for s in j.get("secondaryLocations") or []:
            where.append(s.get("location") or "")
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        where.append(" ".join(filter(None, (addr.get("addressLocality"), addr.get("addressCountry")))))
        locs, cities = german_places(where)
        if not locs:
            continue
        sal = None
        for c in ((j.get("compensation") or {}).get("summaryComponents") or []):
            if c.get("compensationType") == "Salary":
                sal = salary_fields(c.get("minValue"), c.get("maxValue"),
                                    c.get("currencyCode"), c.get("interval"))
                break
        yield row(co, j["id"], j.get("title"), j.get("jobUrl"), posted, locs, cities,
                  j.get("descriptionHtml") or j.get("descriptionPlain") or "",
                  remote=bool(j.get("isRemote")) or j.get("workplaceType") == "Remote",
                  emp=emp_type(j.get("employmentType")), salary=sal)


def lever(co, keep):
    data = None
    for host in ("api.lever.co", "api.eu.lever.co"):
        try:
            data = get_json(f"https://{host}/v0/postings/{co['slug']}?mode=json")
        except Exception:
            continue
        if data:
            break
    for j in data or []:
        posted = ts(j.get("createdAt"))
        if not keep(j.get("text"), posted):
            continue
        cat = j.get("categories") or {}
        where = [cat.get("location") or ""] + list(cat.get("allLocations") or [])
        locs, cities = german_places(where)
        if not locs:
            continue
        parts = [j.get("descriptionPlain") or ""]
        for l in j.get("lists") or []:
            parts += [l.get("text") or "", l.get("content") or ""]
        parts.append(j.get("additionalPlain") or "")
        s = j.get("salaryRange") or {}
        yield row(co, j["id"], j.get("text"), j.get("hostedUrl"), posted, locs, cities,
                  "\n".join(parts), remote=j.get("workplaceType") == "remote",
                  emp=emp_type(cat.get("commitment")),
                  salary=salary_fields(s.get("min"), s.get("max"), s.get("currency"),
                                       s.get("interval")))


def personio(co, keep):
    url = f"https://{co['slug']}.jobs.personio.de/xml?language=en"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        root = ET.fromstring(r.read())
    for p in root.iter("position"):
        g = lambda tag: (p.findtext(tag) or "").strip()
        posted = ts(g("createdAt"))
        if not keep(g("name"), posted):
            continue
        offices = [g("office")] + [(o.text or "") for o in p.iter("office")][1:]
        # Personio offices are bare city names. A German company's feed is read as
        # Germany unless the office is plainly somewhere else.
        locs, cities = german_places(offices)
        if not locs:
            if any(NOT_GERMANY.search(o) for o in offices if o):
                continue
            locs, cities = ["Germany"], []
        desc = "\n".join(f"{d.findtext('name') or ''}\n{d.findtext('value') or ''}"
                         for d in p.iter("jobDescription"))
        yield row(co, g("id"), g("name"),
                  f"https://{co['slug']}.jobs.personio.de/job/{g('id')}", posted, locs, cities,
                  desc, remote=any(REMOTE_RE.search(o or "") for o in offices),
                  emp=emp_type(g("schedule") or g("employmentType")))


def smartrecruiters(co, keep):
    base = f"https://api.smartrecruiters.com/v1/companies/{co['slug']}/postings"
    offset = 0
    while True:
        data = get_json(f"{base}?country=de&limit=100&offset={offset}")
        content = data.get("content") or []
        for j in content:
            posted = ts(j.get("releasedDate"))
            if not keep(j.get("name"), posted):
                continue
            loc = j.get("location") or {}
            city = (loc.get("city") or "").strip()
            locs = [", ".join(x for x in (city, "Germany") if x)]
            try:   # the list carries no description, so read the one posting
                d = get_json(f"{base}/{j['id']}")
                sec = (d.get("jobAd") or {}).get("sections") or {}
                desc = "\n".join((sec.get(k) or {}).get("text") or "" for k in
                                 ("jobDescription", "qualifications", "additionalInformation"))
            except Exception:
                desc = ""
            yield row(co, j["id"], j.get("name"),
                      f"https://jobs.smartrecruiters.com/{co['slug']}/{j['id']}", posted, locs,
                      [city] if city else [], desc, remote=bool(loc.get("remote")),
                      emp=emp_type((j.get("typeOfEmployment") or {}).get("label")))
        offset += len(content)
        if not content or offset >= (data.get("totalFound") or 0):
            break


def recruitee(co, keep):
    # A slug with a dot is a careers site on the company's own domain.
    host = co["slug"] if "." in co["slug"] else f"{co['slug']}.recruitee.com"
    data = get_json(f"https://{host}/api/offers/")
    for j in data.get("offers") or []:
        posted = ts(j.get("published_at") or j.get("created_at"))
        if not keep(j.get("title"), posted):
            continue
        places = [j] + list(j.get("locations") or [])
        if not any((p.get("country_code") or "").upper() == "DE" for p in places):
            continue
        cities = list(dict.fromkeys(p.get("city") for p in places
                                    if (p.get("country_code") or "").upper() == "DE" and p.get("city")))
        locs = [f"{c}, Germany" for c in cities] or ["Germany"]
        yield row(co, j["id"], j.get("title"), j.get("careers_url"), posted, locs, cities,
                  (j.get("description") or "") + "\n" + (j.get("requirements") or ""),
                  remote=bool(j.get("remote")), emp=emp_type(j.get("employment_type_code")))


def post_json(url, body, tries=3):
    """POST with the same identity and retry rules as fetch_free.get_json."""
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if attempt == tries - 1 or not (e.code == 429 or e.code >= 500):
                raise
            try:
                wait = min(int(e.headers.get("Retry-After") or 0), 60)
            except ValueError:
                wait = 0
            time.sleep(wait or 10 * (attempt + 1))


def posted_ago(text):
    """Workday lists "Posted Today", "Posted 3 Days Ago" or "Posted 30+ Days Ago"."""
    t = (text or "").lower()
    if "today" in t:
        return 0
    if "yesterday" in t:
        return 1
    m = re.search(r"(\d+)\+?\s*day", t)
    return int(m.group(1)) + (1 if "+" in t else 0) if m else None


def gem(co, keep):
    data = get_json(f"https://api.gem.com/job_board/v0/{co['slug']}/job_posts/")
    for j in data or []:
        main = (j.get("location") or {}).get("name", "")
        posted = ts(j.get("first_published_at") or j.get("created_at"))
        if not keep(j.get("title"), posted):
            continue
        where = [main]
        if not DE_RE.search(main) and (not main or GENERIC_RE.match(main)):
            where += [(o.get("location") or {}).get("name") or o.get("name") or ""
                      for o in j.get("offices") or []]
        locs, cities = german_places(where)
        if locs:
            yield row(co, j["id"], j.get("title"), j.get("absolute_url"), posted, locs, cities,
                      j.get("content") or j.get("content_plain") or "",
                      remote=j.get("location_type") == "remote" or bool(REMOTE_RE.search(main)),
                      emp=emp_type(j.get("employment_type")))


def workday_germany(facets, parent=None):
    """The appliedFacets entry that limits a Workday site to Germany, if it has one.
    The facet is named differently on every site (locationCountry, Country, a long
    custom name) and can sit inside a group, so it is found by its label."""
    for f in facets or []:
        param = f.get("facetParameter") or parent
        for v in f.get("values") or []:
            if "values" in v:
                hit = workday_germany([v], v.get("facetParameter") or param)
                if hit:
                    return hit
            elif v.get("descriptor") in ("Germany", "Deutschland") and param:
                return {param: [v["id"]]}
    return None


def workday(co, keep):
    host, _, site = co["slug"].partition("/")
    if host.endswith("myworkdaysite.com"):
        # wdN.myworkdaysite.com/recruiting/<tenant>/<site>, written "<host>/<tenant>/<site>"
        tenant, _, site = site.partition("/")
        public = f"https://{host}/recruiting/{tenant}/{site}"
    else:
        tenant = host.split(".")[0]
        public = f"https://{host}/{site}"
    base = f"https://{host}/wday/cxs/{tenant}/{site}"

    def search(facets, q, offset):
        data = post_json(f"{base}/jobs", {"appliedFacets": facets, "limit": WORKDAY_PAGE,
                                          "offset": offset, "searchText": q})
        time.sleep(WORKDAY_PAUSE)
        return data

    # Workday has no feed, only a search, and with no search text it lists the newest
    # jobs first. So the reader lists the site through its own Germany filter when
    # it has one, else the whole site, and stops paging once the jobs are older than
    # the window. On most sites that is one or two requests.
    first = search({}, "", 0)
    facets = workday_germany(first.get("facets")) or {}
    total, seen = None, set()
    for page in range(WORKDAY_LIST_PAGES):
        data = first if (not facets and page == 0) else search(facets, "", page * WORKDAY_PAGE)
        if total is None:       # later pages report a total of 0
            total = data.get("total") or 0
        hits = data.get("jobPostings") or []
        oldest = 0
        for j in hits:
            path = j.get("externalPath")
            ago = posted_ago(j.get("postedOn"))
            oldest = max(oldest, ago or 0)
            rough = time.time() - (ago if ago is not None else 0) * 86400
            if not path or path in seen or ago is None or not keep(j.get("title"), rough):
                continue
            seen.add(path)
            info = (get_json(f"{base}{path}") or {}).get("jobPostingInfo") or {}
            time.sleep(WORKDAY_PAUSE)
            where = [info.get("location") or j.get("locationsText") or ""]
            where += list(info.get("additionalLocations") or [])
            where.append((info.get("country") or {}).get("descriptor") or "")
            locs, cities = german_places(where)
            if not locs:
                continue
            posted = ts(info.get("startDate")) or rough
            yield row(co, info.get("jobReqId") or path.rsplit("_", 1)[-1],
                      info.get("title") or j.get("title"),
                      info.get("externalUrl") or f"{public}{path}", posted,
                      locs, cities, info.get("jobDescription") or "",
                      remote=bool(REMOTE_RE.search(" ".join(where) + " " +
                                                   (info.get("remoteType") or ""))),
                      emp=emp_type(info.get("timeType")))
        if (len(hits) < WORKDAY_PAGE or (page + 1) * WORKDAY_PAGE >= total
                or oldest > WINDOW_DAYS):
            break


READERS = {"greenhouse": greenhouse, "ashby": ashby, "lever": lever, "personio": personio,
           "smartrecruiters": smartrecruiters, "recruitee": recruitee, "workday": workday,
           "gem": gem}


def main():
    companies_path, cfg_path, days, out = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
    companies = json.load(open(companies_path, encoding="utf-8"))
    cfg = json.load(open(cfg_path, encoding="utf-8"))
    title_ok = make_title_filter(cfg)
    global WINDOW_DAYS
    WINDOW_DAYS = days
    cutoff = time.time() - days * 86400

    def keep(title, posted):
        return posted is not None and posted >= cutoff and title_ok(title)

    def one(co):
        reader = READERS.get(co.get("ats"))
        if not reader:
            warn(f"{co.get('name')}: unknown ats {co.get('ats')!r}, skipped")
            return co, []
        try:
            return co, list(reader(co, keep))
        except Exception as e:   # one company down must not cost the others
            warn(f"{co['name']} ({co['ats']}/{co['slug']}) failed, skipped for this run: {e}")
            if co.get("ats") == "workday" and "429" in str(e):
                time.sleep(WORKDAY_COOLDOWN)   # let the shared Workday host recover
            return co, []

    def workday_in_turn(cos):
        # Every Workday site is served from the same hosts, which limit requests per
        # caller, so the sites are read one after another rather than side by side.
        return [one(co) for co in cos]

    workday_cos = [co for co in companies if co.get("ats") == "workday"]
    other_cos = [co for co in companies if co.get("ats") != "workday"]
    rows, by_ats = [], {}
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        wd = ex.submit(workday_in_turn, workday_cos)
        results = list(ex.map(one, other_cos)) + wd.result()
    for co, got in results:
        rows += got
        by_ats[co["ats"]] = by_ats.get(co["ats"], 0) + len(got)
    seen, unique = set(), []
    for r in rows:
        if r["id"] not in seen:
            seen.add(r["id"])
            unique.append(r)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(unique, f, ensure_ascii=False)
    print(f"company feeds: {len(unique)} matching jobs from {len(companies)} companies", flush=True)
    print(json.dumps(by_ats))


if __name__ == "__main__":
    main()
