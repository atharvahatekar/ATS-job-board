# Stellar · Data & AI jobs in Germany

A free job board that refreshes every weekday. The name plays on *Stelle*, German for job.

A static job board that shows the latest jobs from your Apify (Fantastic Jobs) task.
Once a day a GitHub Action starts the task, waits for it, merges the results into a
rolling 14-day window in `data/jobs.json`, and commits. GitHub Pages serves the page.
No server, no cost on a public repo, and no Apify-side schedule to keep in sync.

## Files

```
index.html                     the board (open it to preview)
apify_input.json               the search — POSTed to Apify as the run input
data/jobs.json                 the data the board reads (Action overwrites this daily)
data/meta.json                 when the last run happened and whether it was complete
data/descriptions.json         each role's description, loaded when you open a role
scripts/fetch_free.py          pulls the free sources (Bundesagentur, Arbeitnow)
scripts/fetch_jooble.py        pulls German jobs from the Jooble API (optional, needs a free key)
scripts/fetch_ats.py           reads the career feeds of the companies in data/companies.json
data/companies.json            the companies followed directly, with their feed
scripts/enrich.py              reads German level, skills and experience from each ad
scripts/digest.py              emails the day's best matches (optional, see below)
data/jooble_seen.json          the first date seen for each Jooble ad
data/digest_sent.json          ids already emailed, so a role is never sent twice
.github/workflows/refresh.yml  the daily cron that pulls from Apify and the free sources
```

## Setup (about 10 minutes)

1. Create a new **public** GitHub repo and upload these files, keeping the folder
   structure exactly (the workflow must live at `.github/workflows/refresh.yml`).

2. Add your Apify token as a secret.
   Repo → Settings → Secrets and variables → Actions → New repository secret
   - Name `APIFY_TOKEN`
   - Value your Apify API token (Apify Console → Settings → Integrations → API token)

3. Add your task id as a variable (same page, "Variables" tab → New variable).
   - Name `APIFY_TASK_ID`
   - Value your task id, shown in the task URL. It looks like `username~my-task-name`.

4. Turn on Pages.
   Repo → Settings → Pages → Build and deployment → Source: **Deploy from a branch**,
   Branch: `main`, folder: `/ (root)`. Save. Your URL appears after a minute.

5. Run it once by hand to fill real data.
   Repo → Actions → "Refresh job board" → Run workflow. When it finishes,
   `data/jobs.json` holds your latest run and the board shows real jobs.

That's it. After this it refreshes daily at 14:05 UTC (16:05 CEST / 15:05 CET).

Leave the Apify task **unscheduled** — the Action starts each run itself. An Apify
schedule on top of it would just run the task a second time for nothing.

## Changing the search

`apify_input.json` is the search, and the workflow POSTs it as the run body. Edit it
here, commit, and the next run uses it — the task input saved in the Apify console is
overridden key by key. Keeping the search in git is the point: a board is only
meaningful if you can see what query produced it, and a change made in the console
leaves no record of when or why the board's meaning shifted.

Three consequences worth knowing:

- The merge is **shallow**. A key that exists only in the console still applies,
  invisibly. Keep this file an exact mirror of the console input so that never bites.
- `timeRange` and `limit` are overwritten by the workflow on every run (see backfill
  below), so editing those two here only sets the normal-day baseline.
- `locationSearch` also scopes the **rolling window**, not just the fetch. Rows already
  on the board are re-checked against it every run, so removing a country drops its
  roles on the next refresh instead of leaving them there for `WINDOW_DAYS`, and adding
  one back lets its roles return with no other change. Terms are matched as substrings
  of a posting's full location, so cities and regions (`"Berlin"`, `"Bavaria"`) scope
  the board as well as country names do, and a posting listing several offices stays
  on the board if any one of them is in scope. An empty `locationSearch` filters
  nothing.

The actor's input schema is public, so key names can be checked rather than guessed:

```bash
curl -s https://api.apify.com/v2/acts/fantastic-jobs~career-site-job-listing-api/builds/default \
  | jq -r '.data.inputSchema | fromjson | .properties | keys[]'
```

Watch for deprecated aliases: `aiHasSalary`, `includeLinkedIn` and
`remote only (legacy)` are older names for `hasSalary`, `includeCompanyDetails` and
`aiWorkArrangementFilter`. Setting both a key and its alias works only while they
agree — worth deleting from the console and this file together.

`titleSearch` and `titleExclusionSearch` match whole phrases, not substrings, so
`"data science"` does not match `"data scientist"` and both need listing. Exclusions
are per-language, so the list has to track `locationSearch`: a Germany-only search
needs `werkstudent` and `praktikum`, and adding Sweden or Poland back means restoring
their words for student and intern roles at the same time, or those roles start
appearing on the board again. `aiLanguageFilter` needs the same treatment.

Search for **role names, not topics**. `"artificial intelligence"`, `"applied ai"` and
`"generative ai"` match anything AI-adjacent — sales engineers, product designers, QA
leads, transformation consultants — because the topic appears in titles that aren't the
job you want. `"ai engineer"` matches far less because the phrase has to be adjacent:
it does not reach `"AI Sales Engineer"` or `"AI Test Engineer"`.

### German level, skills and experience

`scripts/enrich.py` runs on each day's rows before the merge, while the full ad text
is still there, and adds three fields.

- `german` is `required`, `plus`, `not_required` or `unmentioned`. It reads the ad
  sentence by sentence and only counts sentences about German as a language, such
  as "fluent German", "Deutschkenntnisse" or "German and English". That keeps "our
  German team" from reading as a requirement. An ad written in German counts as
  `required`.
- `tech` is the list of known tools and methods the ad names, matched against a
  fixed list (`SKILLS` in the script) so that "sklearn" and "scikit-learn" count as
  one. Add an entry there to teach it a new skill.
- `exp_hint` is the years of experience the ad asks for, put in the same buckets as
  `ai_experience_level`. It is only set when that field is empty. When the ad states
  no years, a title with Senior, Sr., Lead, Principal, Staff or Expert counts as 5-10
  years and a title with Junior or Graduate as 0-2.
- `agency` is set when the ad says it is posted for a client ("im Auftrag unseres
  Kunden", "on behalf of our client", Arbeitnehmerüberlassung). The board also
  treats a company name like Hays, Randstad or "...Recruiting" as an agency.
- City names get one spelling each (München and Munich both become Munich), so a
  role found on two sources does not list the same city twice.

These are plain text rules, so they are free and give the same answer every time.
They can still misread an unusual ad. To get the Bundesagentur ad text, the fetch
makes one extra request per matching job.

### Free sources

Each run also pulls two free sources through `scripts/fetch_free.py`.

- **Bundesagentur für Arbeit.** The federal job board and the largest single source
  of German postings. It often lists a salary range, which shows on the card.
- **Arbeitnow.** A public job board API. Its terms ask for a link back, and every
  card from it links to arbeitnow.com.

Both use the same `titleSearch` and `titleExclusionSearch` as the Apify run, so this
file is still the single place that defines the search. `removeAgency` also drops
temp agency and private placement postings from the Bundesagentur. These sources only
cover Germany, so they are not scoped by `locationSearch`.

A normal day looks back two days and a catch-up run looks back seven. Repeats are
dropped by id. When a source is down, the run logs a warning and carries on with the
others.

### Jooble

`scripts/fetch_jooble.py` reads German jobs from the [Jooble API](https://de.jooble.org/api/about),
which is made for showing its jobs on other websites. It is optional. Ask for a free key
on **de.jooble.org** (a key from jooble.org only covers the US) and save it as the
repository secret `JOOBLE_API_KEY`. Without it the run skips Jooble.

- **Requests.** A run uses at most 40 of the 100 a day, so two runs fit in one day. Past
  the limit the run logs a warning and carries on with the other sources.
- **Only an extract of each ad.** The skills and German level are read from that, so they
  can be incomplete. An extract that does not mention German leaves the level empty, and
  the daily email leaves Jooble roles out.
- **Dates.** Jooble gives the last update, which an old ad can renew.
  `data/jooble_seen.json` keeps the first date of each ad, a role that another source
  already brought takes the earlier date, and an older date left in the ad's title or
  company name counts too.
- **Left out.** Ads without a company name, part-time jobs, thesis places, retraining
  courses and dual-study places.
- **Last in the merge.** When another source has the same role, that row is kept, with
  its full description and direct link. Jooble's own links go through jooble.org.

### Company career feeds

Many employers post their roles on a hosted applicant tracking system that has a free
public job feed. `data/companies.json` lists about 185 of them, each as a name, the
service and the company's handle on it:

```
{"name": "GetYourGuide", "ats": "ashby", "slug": "getyourguide"}
```

`scripts/fetch_ats.py` reads all of them on every run. It supports `greenhouse`,
`ashby`, `lever`, `personio`, `smartrecruiters`, `recruitee`, `gem` and `workday`, keeps roles in
Germany that pass the same title rules, and gets the full ad text, so the German,
skills and experience labels are read from the real description. These feeds list
every open role, so each run reads the whole board window and the merge drops
repeats. A company whose feed is down is a warning, not a failed run.

To follow another company, open its careers page and look at where the job links
go. `boards.greenhouse.io/<slug>`, `jobs.ashbyhq.com/<slug>`, `jobs.lever.co/<slug>`,
`<slug>.jobs.personio.de`, `jobs.smartrecruiters.com/<slug>` and
`<slug>.recruitee.com` and `jobs.gem.com/<slug>` each give you the slug. Add a line
with it. When the careers page is on the company's own site, open one job and look at
where its Apply button goes. A Recruitee site on the company's own domain, such as
`jobs.idealo.com`, uses that domain as the slug.

Workday has no feed, only a search, and with no search text it lists the newest jobs
first. The reader lists the German jobs through the site's own Germany filter, or
the whole site when it has none, and stops paging once the jobs are older than the
window, so most sites cost one or two requests. Its slug is the host and
site from the careers URL, without the language part:

```
https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite
{"name": "NVIDIA", "ats": "workday", "slug": "nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"}
```

A few sites live on `wdN.myworkdaysite.com/recruiting/<tenant>/<site>` instead. Drop the
`recruiting` part from the slug:

```
https://wd3.myworkdaysite.com/recruiting/magna/Magna
{"name": "Magna", "ats": "workday", "slug": "wd3.myworkdaysite.com/magna/Magna"}
```

All Workday sites are served from the same hosts, which limit how often one caller
may ask. The run therefore reads the Workday sites one after another, three seconds
apart. A site that answers "too many requests" gets two more tries, waiting as it
asks, and is then skipped with a warning, after which the run pauses 20 seconds before
the next Workday site. A company on SuccessFactors, Phenom, iCIMS, Taleo or its own site has no public
feed and cannot be added this way.

These companies post only a few Data and AI roles in Germany at any time, so expect
a handful of new rows a week rather than dozens. Many of them also reach the board
through Apify, and those merge into one card.

The same role often arrives from more than one source. The merge keeps one row when
the first two words of the company and the whole title agree after lower-casing and
stripping gender markers like `(m/w/d)`. The Apify ATS row is kept first because it has
the AI fields, then the company feed row, then the Bundesagentur row, and Jooble last. The card's source pill shows `+1` and lists the
other sources on hover. When names differ too much to match, both rows stay, because
a duplicate card costs less than a missing role.

Rows from these sources have no AI experience level. They use `exp_hint` instead,
and a row with no hint counts as "not stated" and stays visible under the default
experience filter.

### What a run costs

The actor bills **per job returned** (an `apify-default-dataset-item` event each, plus
a small actor-start fee), last published at $0.012/job — check your own rate in the
Apify console. So `limit` is not a safety valve, it is the cost ceiling: at the
current `limit` of 50 a normal day is about $0.60, and the workflow triples it on a 7d
catch-up, so a missed day is about $1.80 rather than an open-ended bill. Narrowing
`titleSearch` or `locationSearch` lowers the bill only because fewer rows come back —
the ceiling is `limit` either way.

## Changing everything else

- **Time of day**: edit the `cron` line in `refresh.yml`. It's UTC and ignores DST, so
  a fixed cron drifts an hour against local time when the clocks change.
  `5 14 * * *` = 14:05 UTC. Later runs catch more of the same weekday's postings, since
  jobs take 1-2 hours to reach the API after they're posted; anything missed is picked
  up by the next day's run rather than lost.
- **How long roles stay listed**: `WINDOW_DAYS` in `refresh.yml` (default 14). Runs are
  de-duplicated by job id, so a role keeps its original posting date as it ages off.
  Use a multiple of seven: any other number holds more of some weekdays than others, so
  the board's mix shifts depending on which day you look at it.
- **How many roles fit**: `MAX_RECORDS` (default 1200). If more roles fall inside the
  window than this, the board shows the newest `MAX_RECORDS` and says so — in the run
  summary and in a banner on the page. It never truncates silently. The two settings
  have to agree: at 75 roles a day a 14-day window holds ~1,050, which fits, but a
  30-day window would hold ~2,250 and spend most of the month truncated.
- **Title and tagline**: edit the two marked lines near the top of `index.html`.
- **Different field names**: the `FIELD MAP` block at the top of the `<script>` in
  `index.html` maps dataset keys to what the card shows.

### Adding a field to a card

Rows are projected down to the fields the board renders before they are stored. The
raw record is ~3.3 KB and about three quarters of it is text no card shows —
`ai_keywords`, `ai_core_responsibilities`, `ai_requirements_summary`, `ai_benefits`,
the un-normalised `locations`, lat/lng/timezones. Dropping it is what makes a
1200-row board a ~900 KB fetch instead of ~4 MB.

So a new field needs two edits: add the key to `slim` in `refresh.yml`, and read it in
the `FIELD MAP` in `index.html`. Every row on the board is re-projected on every run,
so the field appears on old rows too — no reset needed.

## Using the board

- **Filters**: city, experience level, German level, source, and toggles for
  remote, pay shown, unseen only, marked roles and agencies. Every filter is in the URL, so a filtered view is a link you can send
  yourself. On a phone only search shows, and a **Filters** button opens the rest,
  with a badge counting the filters that are on.
- **The top of the page** has a search box with a city picker, one-click chips for
  common roles (Data Scientist, ML Engineer, AI Engineer and so on) plus "No German
  needed", and live counts. The chips match the job title only. They and the city
  are filters like any other, so they show in the URL and in the sticky bar below.
- **Agencies** are hidden by default. The count line says how many, and the toggle
  shows them with an Agency pill.
- **Duplicates**: a cloned "Copy of ..." posting merges with the original, and the
  prefix is dropped from titles.
- **Experience** defaults to "Up to 5 yrs or not stated". Rows with no AI level get
  one read from the ad text ("3+ years", "mind. 2 Jahre") where the ad states it.
- **German level** comes from the ad text. "German required" means the ad asks for
  German or is written in German. "No German required" hides only those, so it
  still shows ads that call German a plus, say it is not needed, or never mention it.
  Rows fetched before this existed have no label and pass every German filter.
- **My skills** opens a box where you list your skills, separated by commas. Each card
  then shows a match pill such as `Match 75% · 6/8`, meaning you have 6 of the 8
  skills the ad names. Hover it to see which ones are missing. "Best match" sorts
  by it, and gives ads that name more skills a little more weight, so 9 of 11 ranks
  above 4 of 4. Ads naming fewer than three known skills get no score. The list
  is kept in this browser only and is never uploaded.
- **Search** covers title, company, location and the AI-extracted skill list. The
  skills aren't shown on a card — the phrasing varies too much between postings to be
  worth the space — but they are indexed, which is how a search for `PyTorch` or
  `Kubernetes` finds roles whose titles never mention either.
- **Tracking applications**: each card has ☆ (save for later), ✓ (applied) and ✕
  (not interested). Marked roles leave the main list. **My pipeline** groups what you
  track into Saved, Applied, Interview, Offer and Rejected, with the date of each
  change, and a dropdown on each role moves it along. A tracked role stays there after
  it drops off the 14-day board, flagged "No longer on the board".
- **Export and Import** in My pipeline save your tracked roles and skills to a JSON
  file and load them back. Use it to move to another device or browser, or as a
  backup. Importing merges, and the newer change to a role wins. All of this lives in
  your browser's `localStorage`; there is no backend.
- **Unseen only** shows the roles you have not looked at yet. A role counts as seen
  once most of its card or row has been on screen. The count line shows how many in
  the current view are unseen.
- **Cards or List**: the switch above the board. List shows one line per role, about
  four times as many per screen. The choice is remembered in this browser.
- **NEW** flags roles that weren't there on your last visit, by id rather than by date,
  so a role backfilled with an older posting date still counts as new to you.
- **Theme** follows your OS until you click the toggle, which then sticks.
- **Role details**: click anywhere on a card (or a row title in List) to open the
  role in a panel. It shows the description with its paragraphs and bullet points,
  the skills the ad names (yours ticked, the rest dashed), every source that lists
  it, an Apply button and a dropdown to track it. Esc, ✕ or the Back button closes
  it. The panel has its own link (`?job=<id>`), so Ctrl+click opens it in a new tab.
  Descriptions sit in `data/descriptions.json`, apart from `data/jobs.json`, and load
  only the first time you open a role. Roles that were on the board before this
  change have none until they are fetched again, and the panel links to the posting.
- **Skills on the card**: with your skills set, each card lists which of them the ad
  names, and the ones it asks for that you did not list ("Missing dbt, GCP").
- **Copy for CV tailoring**, in the panel, copies the company, role, location, link
  and description as plain text, ready to paste into a CV-tailoring prompt.
- **My views**, above the board, saves the filters you have set as a named,
  one-click view ("My daily": no German required, best match first). Views live in
  this browser and are included in Export and Import.

## Daily email (optional)

After each weekday refresh, `scripts/digest.py` can email you up to 10 of the newest
roles that fit: no German required (or German a plus, or an English ad that never
mentions it), under 5 years or not stated, not an agency, and sharing the most skills
with yours. It looks back 4 days, so Monday's email covers the weekend, and it never
sends the same role twice. On a day with nothing good it sends nothing.

It is off until you add these repository secrets (Settings → Secrets and variables →
Actions). Your address and skills live only there, never in this public repo.

| Secret | Value |
|---|---|
| `MAIL_TO` | the address the digest goes to |
| `MY_SKILLS` | your skills, comma separated, the same list as "My skills" |
| `SMTP_HOST` | your mail provider's SMTP server |
| `SMTP_PORT` | `587` (or `465`) |
| `SMTP_USER` | the SMTP login |
| `SMTP_PASSWORD` | the SMTP password or app password |
| `MAIL_FROM` | optional, the sender address if it differs from `SMTP_USER` |

Two free ways to send:

- **Gmail**: turn on 2-Step Verification, create an app password at
  myaccount.google.com/apppasswords, then use `smtp.gmail.com`, port `587`, your Gmail
  address as `SMTP_USER` and the app password as `SMTP_PASSWORD`.
- **Resend** (resend.com, 100 emails a day free): sign up with the address you want
  the digest at, create an API key, then use `smtp.resend.com`, port `587`, user
  `resend`, the API key as the password, and `Stellar <onboarding@resend.dev>` as
  `MAIL_FROM`. Without your own domain Resend only delivers to your own sign-up
  address, which is all the digest needs.

To see the email without sending it:

```
MY_SKILLS="Python, SQL, PyTorch" python scripts/digest.py data/jobs.json data/digest_sent.json --preview digest.html
```

A mail problem never fails the refresh. Check the "Email the daily digest" step in
the run log to see what was picked and whether it went out.

## Two things to know

- **Never put your Apify token in `index.html`.** It stays a repo secret and only the
  Action (server side) ever sees it. The browser only reads the already-fetched
  `data/jobs.json`.
- **A failing cron is invisible.** The board doesn't break when a run fails, it just
  quietly stops being current. So a failed run opens a GitHub issue (reusing the same
  one rather than filing a new one each day), and `data/meta.json` is written on every
  successful run — which both puts a "refreshed 5h ago" line in the footer and
  guarantees a daily commit, so GitHub never pauses the schedule for 60 days of repo
  inactivity.

A missed day is also survivable: each run compares `last_run` in `data/meta.json`
against now, and if more than 36 hours have passed it pulls the `7d` range instead of
`24h`. De-duplication by id makes the overlap free.

## If you'd rather not use a public repo

Public repos get unlimited free Action minutes. A private repo works the same but spends
from the 2,000 free minutes/month; a once-a-day job uses only a minute or two, so you'd stay
well inside the free tier either way.
