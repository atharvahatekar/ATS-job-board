"""Email the day's best roles from the board.

Picks up to 10 roles posted in the last few days that
  - need no German, or call it a plus, or are English ads that never mention it
  - ask for under 5 years of experience, or do not say
  - are not posted by a recruiting agency
  - do not come from Jooble, whose short extracts are too little to match on
  - share the most skills with yours
and sends them as one HTML email. A role is only ever sent once: the ids that went
out are kept in data/digest_sent.json, which the workflow commits.

Settings come from the environment, so nothing personal sits in this public repo.
Set them as repository secrets:
  MAIL_TO        where the digest goes
  MY_SKILLS      your skills, comma separated, the same list as "My skills" on the board
  SMTP_HOST      for example smtp.gmail.com or smtp.resend.com
  SMTP_PORT      587 (STARTTLS) or 465 (SSL). Default 587
  SMTP_USER
  SMTP_PASSWORD
  MAIL_FROM      optional, defaults to SMTP_USER
  BOARD_URL      set by the workflow, linked from the email

Usage:
  python scripts/digest.py data/jobs.json data/digest_sent.json
  python scripts/digest.py data/jobs.json data/digest_sent.json --preview out.html
The preview writes the email to a file and sends nothing.
"""
import html
import json
import os
import re
import smtplib
import ssl
import sys
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

LOOKBACK_DAYS = 4        # weekends and a missed run still reach the next email
MAX_ROLES = 10
MIN_ROLES = 5            # below this the match bar is lowered to fill the email
KEEP_SENT = 2000         # ids remembered, far more than a 14-day board holds
OK_GERMAN = {"plus", "not_required", "unmentioned"}
OK_EXPERIENCE = {"0-2", "2-5", None, ""}

# Same aliases as the board, so a skill counts the same in both places.
SKILL_ALIAS = {
    "sklearn": "scikit-learn", "scikit learn": "scikit-learn", "llms": "llm", "slms": "llm",
    "large language models": "llm", "genai": "llm", "generative ai": "llm",
    "huggingface": "hugging face", "powerbi": "power bi", "k8s": "kubernetes",
    "postgres": "postgresql", "google cloud": "gcp", "amazon web services": "aws",
    "sagemaker": "aws", "pyspark": "spark", "time-series": "time series",
    "time-series forecasting": "forecasting", "agentic rag": "rag", "agents": "ai agents",
    "agentic ai": "ai agents", "vector db": "vector databases", "vector dbs": "vector databases",
    "lora": "fine-tuning", "qlora": "fine-tuning", "fine tuning": "fine-tuning", "ci cd": "ci/cd",
    "ml": "machine learning", "a/b tests": "a/b testing", "ab testing": "a/b testing",
    "rest api": "rest apis", "golang": "go",
}
# Same agency check as the board's company-name rule.
AGENCY_ORG = re.compile(
    r"\b(recruit\w*|personal(?:beratung|dienst\w*|service\w*|vermittlung|management|partner)?|"
    r"staffing|headhunt\w*|talent (?:partners?|solutions|acquisition)|angeheuert|hays|randstad|"
    r"adecco|manpower\w*|gulp|amadeus fire|robert half|michael page|page personnel|experis|brunel|"
    r"etengo|solcom|westhouse|computer futures|jefferson frank|nigel frank|darwin recruitment|"
    r"akkodis|avantgarde experts|tech-recruiting|ferchau|hirexlabs|workidentity|nes global)\b", re.I)
GERMAN_LABEL = {"plus": "German a plus", "not_required": "No German needed",
                "unmentioned": "English ad"}
EXP_LABEL = {"0-2": "0–2 yrs", "2-5": "2–5 yrs"}


def parse_skills(text):
    out = set()
    for s in re.split(r"[,;\n]+|\s/\s", text or ""):
        s = re.sub(r"\s+", " ", s.strip().lower())
        if not s:
            continue
        out.add(SKILL_ALIAS.get(s, s))
        if "time-series" in s or "time series" in s:
            out.add("time series")
        if "forecast" in s:
            out.add("forecasting")
    return out


def posted(row):
    raw = (row.get("date_posted") or row.get("date_created") or "")[:19]
    try:
        return datetime.fromisoformat(raw).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def match(row, skills):
    tech = row.get("tech") or []
    if len(tech) < 3:
        return None
    have = [t for t in tech if t.lower() in skills]
    miss = [t for t in tech if t.lower() not in skills]
    return {"have": have, "miss": miss, "pct": round(100 * len(have) / len(tech)),
            # the board's "Best match" rank: short skill lists count for a little less
            "rank": len(have) / (len(tech) + 2)}


def pick(rows, sent, skills, now):
    since = now - timedelta(days=LOOKBACK_DAYS)
    pool = []
    for r in rows:
        when = posted(r)
        if not when or when < since or str(r.get("id")) in sent:
            continue
        if r.get("source") == "jooble":
            continue
        if r.get("german") not in OK_GERMAN:
            continue
        if (r.get("ai_experience_level") or r.get("exp_hint")) not in OK_EXPERIENCE:
            continue
        if r.get("agency") or AGENCY_ORG.search(r.get("organization") or ""):
            continue
        m = match(r, skills)
        if not m or not m["have"]:
            continue
        pool.append((r, m, when))
    pool.sort(key=lambda x: (x[1]["rank"], x[2]), reverse=True)
    strong = [x for x in pool if len(x[1]["have"]) >= 2 and x[1]["pct"] >= 30]
    chosen = strong[:MAX_ROLES]
    if len(chosen) < MIN_ROLES:
        # A thin day: top up toward five with the next best, but never with a weak
        # match. Fewer good roles beat a padded email.
        fair = [x for x in pool if x not in chosen and len(x[1]["have"]) >= 2 and x[1]["pct"] >= 25]
        chosen += fair[:MIN_ROLES - len(chosen)]
    return chosen


def city_text(r):
    cities = r.get("cities_derived") or [str(l).split(",")[0] for l in r.get("locations_derived") or []]
    cities = list(dict.fromkeys(c for c in cities if c and c.lower() not in ("germany", "deutschland")))
    if not cities:
        return "Germany"
    return " · ".join(cities[:2]) + (f" +{len(cities) - 2}" if len(cities) > 2 else "")


def age_text(when, now):
    h = (now - when).total_seconds() / 3600
    if h < 24:
        return "today" if h >= 1 else "just now"
    d = round(h / 24)
    return "yesterday" if d == 1 else f"{d} days ago"


# ---- the email -----------------------------------------------------------------
# Tables and inline styles, because that is what mail clients render reliably.
INK, MUTED, LINE, ACCENT, PAPER = "#16181d", "#6b7078", "#e4e6ec", "#3d5afe", "#f3f4f7"


def pill(text, fg, bg):
    return (f'<span style="display:inline-block;padding:3px 9px;margin:0 6px 6px 0;border-radius:6px;'
            f'font-size:12px;line-height:16px;color:{fg};background:{bg}">{html.escape(text)}</span>')


def job_block(r, m, when, now):
    e = html.escape
    url = e(r.get("url") or "#")
    pct = m["pct"]
    # the board's match colours: violet, stronger for a good match
    mcol, mbg = ("#40229e", "#ddd3ff") if pct >= 60 else ("#5a3dc2", "#efeaff")
    pills = pill(f"Match {pct}% · {len(m['have'])}/{len(m['have']) + len(m['miss'])}", mcol, mbg)
    pills += pill(GERMAN_LABEL.get(r.get("german"), ""), "#2338c9", "#eef1ff")
    exp = EXP_LABEL.get(r.get("ai_experience_level") or r.get("exp_hint"))
    if exp:
        pills += pill(exp, MUTED, PAPER)
    if r.get("ai_work_arrangement") in ("Remote OK", "Remote Solely"):
        pills += pill("Remote", "#0b6694", "#e0f1fa")
    have = ", ".join(m["have"][:6])
    miss = ", ".join(m["miss"][:4])
    return f"""
<tr><td style="padding:0 0 14px 0">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#ffffff;border:1px solid {LINE};border-radius:12px">
    <tr><td style="padding:18px 20px 16px 20px">
      <div style="font-size:12px;color:{MUTED};margin-bottom:6px">{e(age_text(when, now))} · {e(city_text(r))}</div>
      <a href="{url}" style="font-size:17px;line-height:23px;font-weight:700;color:{INK};text-decoration:none">{e(r.get("title") or "Untitled role")}</a>
      <div style="font-size:14px;color:{MUTED};margin:2px 0 12px 0">{e(r.get("organization") or "")}</div>
      <div>{pills}</div>
      <div style="font-size:13px;line-height:19px;color:{INK};margin-top:4px"><span style="color:#12885f">&#10003;</span> {e(have)}</div>
      {f'<div style="font-size:13px;line-height:19px;color:{MUTED}">Missing {e(miss)}</div>' if miss else ""}
      <div style="margin-top:14px"><a href="{url}" style="display:inline-block;padding:9px 18px;border-radius:9px;background:{ACCENT};color:#ffffff;font-size:14px;font-weight:600;text-decoration:none">View and apply &rarr;</a></div>
    </td></tr>
  </table>
</td></tr>"""


def render(chosen, now, board_url):
    e = html.escape
    day = now.strftime("%A %d %B")
    n = len(chosen)
    blocks = "".join(job_block(r, m, when, now) for r, m, when in chosen)
    board = e(board_url or "#")
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stellar daily</title></head>
<body style="margin:0;padding:0;background:{PAPER};font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif">
<div style="display:none;max-height:0;overflow:hidden">{n} roles that fit you today: no German required, under 5 years, matched to your skills.</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{PAPER}">
<tr><td align="center" style="padding:24px 12px">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px">
    <tr><td style="background:#0f1115;border-radius:14px;padding:26px 24px">
      <table role="presentation" cellpadding="0" cellspacing="0"><tr>
        <td style="width:34px;height:34px;border-radius:10px;background:{ACCENT};color:#ffffff;font-size:18px;text-align:center;vertical-align:middle">&#9733;</td>
        <td style="padding-left:10px;font-size:20px;font-weight:700;color:#ffffff">Stellar</td>
      </tr></table>
      <div style="font-size:26px;line-height:32px;font-weight:700;color:#ffffff;margin-top:18px">{n} {"role" if n == 1 else "roles"} picked for you</div>
      <div style="font-size:14px;line-height:21px;color:#98a0ac;margin-top:6px">{e(day)} · No German required or German a plus · Up to 5 years · Ranked by how many of your skills each ad names</div>
    </td></tr>
    <tr><td style="height:16px"></td></tr>
    {blocks}
    <tr><td align="center" style="padding:6px 0 4px 0">
      <a href="{board}" style="display:inline-block;padding:11px 22px;border-radius:10px;border:1px solid {LINE};background:#ffffff;color:{INK};font-size:14px;font-weight:600;text-decoration:none">Open the full board</a>
    </td></tr>
    <tr><td align="center" style="padding:16px 10px 0 10px;font-size:12px;line-height:18px;color:{MUTED}">
      Sent by your Stellar job board after each weekday refresh. Each role is only sent once.
    </td></tr>
  </table>
</td></tr></table></body></html>"""


def plain(chosen, now, board_url):
    lines = [f"{len(chosen)} roles picked for you · {now:%A %d %B}", ""]
    for r, m, when in chosen:
        lines += [f"{r.get('title')} · {r.get('organization')} · {city_text(r)}",
                  f"Match {m['pct']}% · {GERMAN_LABEL.get(r.get('german'), '')} · {age_text(when, now)}",
                  r.get("url") or "", ""]
    lines.append(f"Full board: {board_url}")
    return "\n".join(lines)


def send(subject, html_body, text_body):
    host, to = os.environ["SMTP_HOST"], os.environ["MAIL_TO"]
    port = int(os.environ.get("SMTP_PORT") or 587)
    user, password = os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"]
    sender = os.environ.get("MAIL_FROM") or user
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender if "<" in sender else formataddr(("Stellar", sender))
    msg["To"] = to
    msg["Message-ID"] = make_msgid(domain="stellar.local")
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) as s:
            s.login(user, password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls(context=ctx)
            s.login(user, password)
            s.send_message(msg)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    preview = sys.argv[sys.argv.index("--preview") + 1] if "--preview" in sys.argv else None
    if preview:
        args = [a for a in args if a != preview]
    jobs_path, sent_path = args[0], args[1]

    skills = parse_skills(os.environ.get("MY_SKILLS", ""))
    if not preview:
        missing = [k for k in ("MAIL_TO", "MY_SKILLS", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD")
                   if not os.environ.get(k)]
        if missing:
            print(f"Digest not set up, skipped. Missing secrets: {', '.join(missing)}")
            return
    if not skills:
        print("::warning::MY_SKILLS is empty, so roles cannot be matched. Digest skipped.")
        return

    rows = json.load(open(jobs_path, encoding="utf-8"))
    try:
        sent = json.load(open(sent_path, encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        sent = []
    now = datetime.now(timezone.utc)
    chosen = pick(rows, set(map(str, sent)), skills, now)
    board_url = os.environ.get("BOARD_URL", "")
    print(f"Digest: {len(chosen)} roles chosen")
    for r, m, _ in chosen:
        print(f"  {m['pct']:3d}%  {r.get('title')} · {r.get('organization')}")
    if not chosen:
        print("Nothing new fits today, so no email.")
        return

    body = render(chosen, now, board_url)
    if preview:
        open(preview, "w", encoding="utf-8").write(body)
        print(f"Preview written to {preview}")
        return
    n = len(chosen)
    subject = f"Stellar · {n} {'role' if n == 1 else 'roles'} for you · {now:%a %d %b}"
    send(subject, body, plain(chosen, now, board_url))
    # Only after a successful send, so a failed email is retried tomorrow.
    sent = (sent + [str(r.get("id")) for r, _, _ in chosen])[-KEEP_SENT:]
    with open(sent_path, "w", encoding="utf-8") as f:
        json.dump(sent, f)
    print(f"Sent to the address in MAIL_TO.")


if __name__ == "__main__":
    main()
