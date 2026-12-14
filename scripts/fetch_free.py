"""Fetch jobs from the free German sources and shape them like the Apify rows.

Two sources, both free and keyless:

  Bundesagentur fuer Arbeit  the federal job board, the largest single source of
                             German postings. Documented by the community at
                             github.com/bundesAPI/jobsuche-api.
  Arbeitnow                  a public job board API (arbeitnow.com/api/job-board-api).
                             Its terms ask for a link back, which every card gives,
                             because the card's Apply link points at arbeitnow.com.

The title rules come from apify_input.json, so one list decides what the board is
about whichever source a row comes from. A source that fails is reported as a
warning and contributes no rows. It never fails the run, because the Apify rows are
still worth committing on a day one of these is down.

Usage: python scripts/fetch_free.py <apify_input.json> <days> <out.json>
Standard library only, so the workflow needs no install step.
"""
import base64
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

UA = "ats-job-board/1.0 (personal job board; github.com/atharvahatekar/ATS-job-board)"
BA_URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
BA_DETAIL_URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails"
BA_KEY = "jobboerse-jobsuche"   # public client id from the community docs, not a secret
AN_URL = "https://www.arbeitnow.com/api/job-board-api"

BA_PAGE_SIZE = 100
BA_MAX_PAGES = 10               # per title term. A broad term stops here, not at 10k rows
AN_MAX_PAGES = 15               # 300 rows a page, newest first. Stops earlier on age
PAUSE = 0.4                     # seconds between requests. Both are free services

BA_UNIT = {"JAHRESGEHALT": "year", "MONATSGEHALT": "month", "STUNDENLOHN": "hour"}

# The English state names Apify uses, so the board's location text reads the same
# whichever source a row came from.
BA_STATE = {
    "BADEN_WUERTTEMBERG": "Baden-Württemberg", "BAYERN": "Bavaria", "BERLIN": "Berlin",
    "BRANDENBURG": "Brandenburg", "BREMEN": "Bremen", "HAMBURG": "Hamburg",
    "HESSEN": "Hesse", "MECKLENBURG_VORPOMMERN": "Mecklenburg-Vorpommern",
    "NIEDERSACHSEN": "Lower Saxony", "NORDRHEIN_WESTFALEN": "North Rhine-Westphalia",
    "RHEINLAND_PFALZ": "Rhineland-Palatinate", "SAARLAND": "Saarland",
    "SACHSEN": "Saxony", "SACHSEN_ANHALT": "Saxony-Anhalt",
    "SCHLESWIG_HOLSTEIN": "Schleswig-Holstein", "THUERINGEN": "Thuringia",
}

# Arbeitnow lists a few roles outside Germany. Its location field is just
# "City, Region", so anything naming one of these is kept off the board.
NOT_GERMANY = re.compile(
    r"\b(austria|österreich|wien|vienna|graz|linz|salzburg|switzerland|schweiz|zürich|"
    r"zurich|basel|bern|geneva|netherlands|amsterdam|rotterdam|poland|warsaw|warszawa|"
    r"spain|madrid|barcelona|portugal|lisbon|france|paris|italy|milan|united kingdom|"
    r"london|ireland|dublin|sweden|stockholm|denmark|copenhagen|czech|prague|usa|"
    r"united states|new york|canada|india|luxembourg|belgium|brussels)\b", re.I)


def warn(msg):
    print(f"::warning::{msg}", flush=True)


def get_json(url, headers=None, tries=3):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json",
                                               **(headers or {})})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            # 429 and 5xx are worth another try after a pause. Anything else is not.
            if attempt == tries - 1 or not (e.code == 429 or e.code >= 500):
                raise
            try:
                wait = min(int(e.headers.get("Retry-After") or 0), 60)
            except ValueError:
                wait = 0
            time.sleep(wait or 10 * (attempt + 1))


# ---- title rules, same meaning as the actor's titleSearch -----------------------
# A term matches when its words appear next to each other in the title, as whole
# words. A trailing ":*" makes the last word a prefix, so "datenanalyst:*" also
# matches "Datenanalystin". Words are compared lower-cased, split on anything that
# is not a letter or digit, so "KI-Engineer" reads as "ki engineer".
def words(s):
    return re.findall(r"[^\W_]+", s.lower())


def compile_terms(terms):
    out = []
    for t in terms or []:
        prefix = t.endswith(":*")
        w = words(t[:-2] if prefix else t)
        if w:
            out.append((w, prefix))
    return out


def has_term(title_words, term):
    w, prefix = term
    n = len(w)
    for i in range(len(title_words) - n + 1):
        window = title_words[i:i + n]
        if window[:-1] == w[:-1] and (
                window[-1].startswith(w[-1]) if prefix else window[-1] == w[-1]):
            return True
    return False


def make_title_filter(cfg):
    include = compile_terms(cfg.get("titleSearch"))
    exclude = compile_terms(cfg.get("titleExclusionSearch"))

    def ok(title):
        tw = words(title or "")
        if include and not any(has_term(tw, t) for t in include):
            return False
        return not any(has_term(tw, t) for t in exclude)
    return ok


def iso(dt):
    """Same shape as Apify's date_posted: UTC, no zone marker."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def drop_empty(d):
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


# ---- Bundesagentur fuer Arbeit ---------------------------------------------------
def fetch_ba(cfg, days, title_ok):
    rows, seen = [], set()
    no_agency = cfg.get("removeAgency", False)
    # The API searches occupation and title text loosely, so each term is sent as
    # free text and the title rules above decide what is kept.
    queries = sorted({t[:-2] if t.endswith(":*") else t for t in cfg.get("titleSearch", [])})
    for q in queries:
        for page in range(1, BA_MAX_PAGES + 1):
            params = {"was": q, "angebotsart": 1, "veroeffentlichtseit": days,
                      "size": BA_PAGE_SIZE, "page": page}
            if no_agency:
                params.update(zeitarbeit="false", pav="false")
            data = get_json(f"{BA_URL}?{urllib.parse.urlencode(params)}", {"X-API-Key": BA_KEY})
            hits = data.get("ergebnisliste") or []
            for j in hits:
                ref = j.get("referenznummer")
                if not ref or ref in seen or not title_ok(j.get("stellenangebotsTitel")):
                    continue
                seen.add(ref)
                row = ba_row(j)
                if row:
                    row["description"] = ba_description(ref)
                    rows.append(row)
            time.sleep(PAUSE)
            if len(hits) < BA_PAGE_SIZE or page * BA_PAGE_SIZE >= (data.get("maxErgebnisse") or 0):
                break
    return rows


def ba_description(ref):
    """The search results carry no description, so read it from the detail call.
    enrich.py needs it for the German and skills fields. A failed call only loses
    those fields for this row."""
    try:
        key = base64.b64encode(ref.encode()).decode()
        d = get_json(f"{BA_DETAIL_URL}/{key}", {"X-API-Key": BA_KEY})
        time.sleep(PAUSE)
        return d.get("stellenangebotsBeschreibung") or ""
    except Exception as e:
        warn(f"arbeitsagentur detail for {ref} failed: {e}")
        return ""


def ba_row(j):
    posted = j.get("datumErsteVeroeffentlichung") or (j.get("veroeffentlichungszeitraum") or {}).get("von")
    if not posted:
        return None
    cities, regions, locs = [], [], []
    for loc in j.get("stellenlokationen") or []:
        a = loc.get("adresse") or {}
        if (a.get("land") or "DEUTSCHLAND") != "DEUTSCHLAND":
            continue
        # "Karlsruhe, Baden" -> "Karlsruhe". The part after the comma is a district.
        city = (a.get("ort") or "").split(",")[0].strip()
        region = BA_STATE.get(a.get("region") or "", "")
        if region == city:          # Berlin, Hamburg, Bremen are city states
            region = ""
        cities.append(city)
        if region:
            regions.append(region)
        locs.append(", ".join(x for x in (city, region, "Germany") if x))
    if not locs:
        return None
    arrangement = "Hybrid" if j.get("homeofficemoeglich") else None
    row = {
        "id": "ba:" + j["referenznummer"],
        "title": j.get("stellenangebotsTitel"),
        "organization": j.get("firma"),
        "url": "https://www.arbeitsagentur.de/jobsuche/jobdetail/"
               + urllib.parse.quote(j["referenznummer"], safe=""),
        "date_posted": posted + "T00:00:00",
        "locations_derived": locs,
        "cities_derived": cities,
        "regions_derived": regions,
        "countries_derived": ["Germany"],
        "source": "arbeitsagentur",
        "source_type": "jobboard",
        "ai_employment_type": ["FULL_TIME"] if j.get("arbeitszeitVollzeit") else None,
        "ai_work_arrangement": arrangement,
    }
    lo, hi = j.get("gehaltsspanneVon"), j.get("gehaltsspanneBis")
    if lo or hi:
        row.update(ai_salary_currency="EUR", ai_salary_min_value=lo, ai_salary_max_value=hi,
                   ai_salary_unit_text=BA_UNIT.get(j.get("verguetungsangabe"), "year"))
    return drop_empty(row)


# ---- Arbeitnow ---------------------------------------------------------------------
def fetch_arbeitnow(days, title_ok):
    rows = []
    cutoff = time.time() - days * 86400
    for page in range(1, AN_MAX_PAGES + 1):
        data = get_json(f"{AN_URL}?page={page}")
        hits = data.get("data") or []
        for j in hits:
            if (j.get("created_at") or 0) < cutoff or not title_ok(j.get("title")):
                continue
            row = an_row(j)
            if row:
                rows.append(row)
        time.sleep(PAUSE)
        # Newest first, so once a whole page is older than the window nothing later is in it.
        if not hits or max(j.get("created_at") or 0 for j in hits) < cutoff \
                or not (data.get("links") or {}).get("next"):
            break
    return rows


def an_row(j):
    # The feed mixes in Arbeitnow's UK, French, Swiss and Dutch sites. Only
    # arbeitnow.com lists German jobs, so the domain decides before the location does.
    if urllib.parse.urlparse(j.get("url") or "").netloc not in ("www.arbeitnow.com", "arbeitnow.com"):
        return None
    location = (j.get("location") or "").strip()
    # Some postings name the country only in the title ("... | United Kingdom | Remote").
    if NOT_GERMANY.search(location) or NOT_GERMANY.search(j.get("title") or ""):
        return None
    parts = [p.strip() for p in location.split(",") if p.strip()]
    city = parts[0] if parts else ""
    region = parts[1] if len(parts) > 1 and parts[1] != city else ""
    types = " ".join(j.get("job_types") or []).lower()
    emp = "FULL_TIME" if "full" in types or "vollzeit" in types else (
          "PART_TIME" if "part" in types or "teilzeit" in types else None)
    return drop_empty({
        "id": "an:" + j["slug"],
        "title": j.get("title"),
        "organization": j.get("company_name"),
        "url": j.get("url"),
        "date_posted": iso(datetime.fromtimestamp(j["created_at"], timezone.utc)),
        "locations_derived": [", ".join(x for x in (city, region, "Germany") if x)],
        "cities_derived": [city] if city else None,
        "regions_derived": [region] if region else None,
        "countries_derived": ["Germany"],
        "source": "arbeitnow",
        "source_type": "jobboard",
        "ai_employment_type": [emp] if emp else None,
        "ai_work_arrangement": "Remote OK" if j.get("remote") else None,
        "description": j.get("description"),
    })


def main():
    cfg_path, days, out = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    cfg = json.load(open(cfg_path, encoding="utf-8"))
    title_ok = make_title_filter(cfg)
    rows, counts = [], {}
    for name, fn in (("arbeitsagentur", lambda: fetch_ba(cfg, days, title_ok)),
                     ("arbeitnow", lambda: fetch_arbeitnow(days, title_ok))):
        try:
            got = fn()
        except Exception as e:   # one source down must not cost the day's other rows
            warn(f"{name} fetch failed, skipped for this run: {e}")
            got = []
        counts[name] = len(got)
        rows += got
        print(f"{name}: {len(got)} matching jobs", flush=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)
    print(json.dumps(counts))


if __name__ == "__main__":
    main()
