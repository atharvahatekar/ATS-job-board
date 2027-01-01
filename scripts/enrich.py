"""Add the fields the board filters and scores on, read from each job's description.

  german    how much German the role asks for. One of
              required      German is a stated requirement, or the ad itself is in German
              plus          German is welcome but not required
              not_required  the ad says German is not needed
              unmentioned   an English ad that does not mention German
  tech      the tools and methods the ad names, from the fixed list in SKILLS below,
            so the board can compare one job with another and with your own skills
  exp_hint  years of experience read from the text ("3+ years", "mind. 2 Jahre"),
            bucketed like ai_experience_level, or guessed from Senior or Junior in
            the title when the text states no years. Only set where that field is empty

  desc      the description as readable text, paragraphs and bullet points kept, at
            most DESC_MAX characters. The workflow moves it out of data/jobs.json into
            data/descriptions.json, which the board loads only when a job is opened

It also gives each city one spelling (München and Munich become Munich).

Runs on the raw rows before the merge, because the descriptions are dropped there.
Plain rules, not an AI model: free, the same answer every run, and each label can
be traced to a phrase in the ad. A row the rules cannot read is left as it was.

Usage: python scripts/enrich.py <rows.json> [<rows.json> ...]   (files are rewritten)
"""
import html
import json
import re
import sys

# ---- skills ------------------------------------------------------------------------
# Canonical name -> pattern, matched case-insensitively on whole words. The board
# shows and compares the canonical names, so "sklearn" and "scikit-learn" count once.
SKILLS = {
    # languages
    "Python": r"python", "SQL": r"sql", "Scala": r"scala", "Java": r"java(?!\s*script)",
    "C++": r"c\+\+", "Go": r"golang", "Rust": r"rust", "JavaScript": r"javascript",
    "TypeScript": r"typescript", "Bash": r"bash|shell scripting", "Julia": r"julia",
    "MATLAB": r"matlab", "SAS": r"sas",
    # ML and data libraries
    "Pandas": r"pandas", "NumPy": r"numpy", "SciPy": r"scipy", "Polars": r"polars",
    "Scikit-learn": r"scikit[- ]?learn|sklearn", "XGBoost": r"xgboost",
    "LightGBM": r"lightgbm", "CatBoost": r"catboost", "Statsmodels": r"statsmodels",
    "PyTorch": r"pytorch|torch", "TensorFlow": r"tensorflow", "Keras": r"keras",
    "JAX": r"jax", "Hugging Face": r"hugging\s?face|huggingface", "spaCy": r"spacy",
    "OpenCV": r"opencv",
    # methods
    "Machine Learning": r"machine learning|maschinelles lernen|maschinellem lernen",
    "Deep Learning": r"deep learning", "NLP": r"nlp|natural language processing",
    "Computer Vision": r"computer vision|bildverarbeitung",
    "LLM": r"llms?|large language models?|generative ai|genai|gen ai",
    "RAG": r"rag|retrieval[- ]augmented generation",
    "AI Agents": r"agentic|ai agents?|multi[- ]agent", "LangChain": r"langchain",
    "LangGraph": r"langgraph", "LlamaIndex": r"llama\s?index",
    "Vector Databases": r"vector (?:databases?|stores?|db)|pinecone|weaviate|qdrant|faiss|pgvector|chroma ?db",
    "Fine-tuning": r"fine[- ]?tuning|lora|qlora|peft",
    "Prompt Engineering": r"prompt engineering",
    "Reinforcement Learning": r"reinforcement learning",
    "Time Series": r"time[- ]series|zeitreihen\w*", "Forecasting": r"forecasting|prognose\w*",
    "Anomaly Detection": r"anomaly detection|anomalieerkennung",
    "Recommender Systems": r"recommend(?:er|ation) systems?|recommendations? engines?",
    "A/B Testing": r"a/b[- ]?test\w*|ab[- ]tests?|experimentation",
    "Statistics": r"statisti\w+", "Causal Inference": r"causal inference|kausal\w*",
    "Bayesian Methods": r"bayes\w*", "Optimization": r"mathematical optimi[sz]ation|operations research",
    # data engineering
    "Spark": r"spark|pyspark", "Databricks": r"databricks", "Snowflake": r"snowflake",
    "BigQuery": r"bigquery", "Redshift": r"redshift", "dbt": r"dbt",
    "Airflow": r"airflow", "Kafka": r"kafka", "Flink": r"flink", "Hadoop": r"hadoop",
    "ETL": r"etl|elt", "Data Warehousing": r"data ?warehous\w*|lakehouse",
    "Data Modeling": r"data model(?:l)?ing|datenmodellierung",
    "PostgreSQL": r"postgres(?:ql)?", "MySQL": r"mysql", "MongoDB": r"mongodb",
    "Elasticsearch": r"elasticsearch|opensearch", "Redis": r"redis",
    # cloud and MLOps
    "AWS": r"aws|amazon web services|sagemaker", "Azure": r"azure",
    "GCP": r"gcp|google cloud|vertex ai", "Docker": r"docker",
    "Kubernetes": r"kubernetes|k8s", "Terraform": r"terraform",
    "CI/CD": r"ci/cd|ci ?cd|continuous (?:integration|delivery|deployment)",
    "GitHub Actions": r"github actions", "Git": r"git(?!hub|lab)",
    "MLflow": r"mlflow", "Kubeflow": r"kubeflow", "MLOps": r"mlops",
    "FastAPI": r"fastapi", "Flask": r"flask", "REST APIs": r"rest(?:ful)? apis?|rest[- ]schnittstellen",
    "gRPC": r"grpc", "Linux": r"linux",
    # BI and visualisation
    "Tableau": r"tableau", "Power BI": r"power ?bi", "Looker": r"looker",
    "Grafana": r"grafana", "Plotly": r"plotly", "Streamlit": r"streamlit",
    "Qlik": r"qlik\w*", "Excel": r"excel",
}
SKILL_RE = {name: re.compile(rf"(?<![\w+#-])(?:{p})(?![\w+#-])", re.I) for name, p in SKILLS.items()}
# A lone "R" is everywhere ("R&D", "Team R"). Count it only beside another language.
R_RE = re.compile(r"\b(?:python|sql|scala|julia|sas)\s*(?:,|/|and|und|or|oder|&)\s*R\b"
                  r"|\bR\s*(?:,|/|and|und|or|oder|&)\s*(?:python|sql|scala|julia|sas)\b", re.I)


def find_skills(text, extra=()):
    found = [name for name, rx in SKILL_RE.items() if rx.search(text)]
    if R_RE.search(text):
        found.append("R")
    # Apify's own AI skill list, mapped onto the same names when it says the same thing.
    for s in extra or ():
        for name, rx in SKILL_RE.items():
            if name not in found and rx.fullmatch(s.strip()):
                found.append(name)
        if s.strip() == "R" and "R" not in found:
            found.append("R")
    return found


# ---- German requirement ------------------------------------------------------------
# Read sentence by sentence, because "German is a plus" and "fluent English" often sit
# in the same paragraph, and the word that decides is in the same sentence as "German".
# Only sentences about German as a language count. "Our German team" or "Deutsche
# Bahn" must not read as a language requirement, so the word has to sit next to a
# language word: fluent, Kenntnisse, C1, "German and English" and so on.
GERMAN_LANG = re.compile(
    r"german\s+(?:language|skills|speaking|speaker|proficiency|fluency|level|knowledge|"
    r"is\b|would|and english|or english|\(|[bc][12]\b)"
    r"|(?:fluent|fluency|proficien\w*|native|speak\w*|written|spoken|command of|knowledge of|"
    r"skills in|level of|business)\s+(?:\w+\s+){0,2}german\b"
    r"|german\s*(?:/|and|&|und)\s*english|english\s*(?:/|and|&|und|as well as|or)\s*german\b"
    r"|deutschkenntnis\w*|deutsch\s*(?:/|und|&|-)\s*(?:und\s+)?englisch\w*|englisch\w*\s*(?:/|und|&)\s*deutsch"
    r"|deutsch\w*\s+(?:in wort|sprach|auf|[bc][12]\b|fließend|verhandlungssicher)"
    r"|(?:fließend\w*|fliessend\w*|verhandlungssicher\w*|sehr gut\w*|gut\w*|sicher\w*)\s+(?:\w+\s+)?deutsch", re.I)
NOT_REQUIRED = re.compile(
    r"no german|german(?:\s+\w+){0,2}\s+(?:is |are )?not (?:required|necessary|needed|a must|mandatory)|"
    r"not require german|without german|don.t (?:need to )?speak german|"
    r"keine deutschkenntnisse|deutsch(?:kenntnisse)? (?:sind |ist )?nicht (?:erforderlich|notwendig|zwingend)", re.I)
PLUS = re.compile(
    r"\b(?:plus|von vorteil|wünschenswert|nice[- ]to[- ]have|advantage|advantageous|beneficial|"
    r"bonus|preferred|ideally|idealerweise|wäre schön|gerne gesehen|willing(?:ness)? to learn|"
    r"bereitschaft,? deutsch|helpful|asset|desirable|optional)\b", re.I)

GERMAN_STOP = set("und der die das mit für wir sie ist ein eine von zu auf den dem bei als oder "
                  "werden unsere deine ihre du dich nicht auch".split())
ENGLISH_STOP = set("and the with for we you is a of to our in on your will are be as or this "
                   "an at by have".split())


def strip_html(s):
    s = html.unescape(s or "")
    s = re.sub(r"\s*\n\s*", ". ", s)          # plain-text ads break lines, not sentences
    s = re.sub(r"<(?:br|/p|/li|/h\d|/div)[^>]*>", ". ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def posting_language(text):
    words = re.findall(r"[a-zäöüß]+", text.lower()[:4000])
    de = sum(w in GERMAN_STOP for w in words)
    en = sum(w in ENGLISH_STOP for w in words)
    if de + en < 20:
        return None
    return "German" if de > en else "English"


def german_level(text, language):
    verdict = None
    for sentence in re.split(r"(?<=[.!?•;])\s+|\s[•·▪-]\s", text):
        if NOT_REQUIRED.search(sentence):
            return "not_required"
        if not GERMAN_LANG.search(sentence):
            continue
        if PLUS.search(sentence):
            verdict = verdict or "plus"
        else:
            return "required"
    if verdict:
        return verdict
    if language == "German":
        return "required"   # an ad written in German expects you to work in German
    if language == "English":
        return "unmentioned"
    return None


# ---- experience --------------------------------------------------------------------
YEARS = re.compile(
    r"(?:at least|minimum(?: of)?|min\.?|mindestens|mind\.)?\s*(\d{1,2})\s*\+?\s*"
    r"(?:-|–|to|bis)?\s*(?:\d{1,2}\s*)?\+?\s*(?:years?|jahre?n?)\b"
    r"[^.]{0,40}?(?:experience|erfahrung|berufserfahrung|work)", re.I)
# The other order: "Berufserfahrung von 1-2 Jahren", "experience of 3+ years".
YEARS_AFTER = re.compile(
    r"(?:experience|erfahrung)[^.]{0,30}?(\d{1,2})\s*\+?\s*(?:(?:-|–|bis|to)\s*\d{1,2}\s*)?\+?\s*(?:years?|jahre?n?)\b", re.I)
ENTRY = re.compile(r"berufseinst\w+|absolvent\w*|graduate|entry[- ]level|junior|einsteiger", re.I)
SENIOR = re.compile(r"\b(?:senior|sr\.?|lead|principal|staff|head of|expert|experte)\b", re.I)


def experience_hint(title, text):
    years = [int(n) for n in YEARS.findall(text) + YEARS_AFTER.findall(text) if 0 < int(n) <= 15]
    if years:
        y = min(years)
        return "0-2" if y < 2 else "2-5" if y < 5 else "5-10" if y < 10 else "10+"
    # No years stated, so the title decides. "Junior/Senior Data Scientist" says
    # both, which tells us nothing.
    entry, senior = ENTRY.search(title or ""), SENIOR.search(title or "")
    if entry and not senior:
        return "0-2"
    if senior and not entry:
        return "5-10"
    return None


# ---- agencies ------------------------------------------------------------------------
# A recruiter posting for a client says so. The board also checks the company name,
# which catches agencies that do not.
AGENCY_TEXT = re.compile(
    r"im auftrag unsere[sr] kunden|f(?:ü|ue)r unseren kunden\b|unser kunde (?:ist|sucht)|"
    r"on behalf of our client\b|\bfor our client\b|our client is\b|"
    r"arbeitnehmer(?:ü|ue)berlassung|personalvermittlung|direktvermittlung", re.I)


# ---- places -------------------------------------------------------------------------
# Apify mostly uses English names, the Bundesagentur uses German ones, and Apify
# itself is not consistent. One spelling per city keeps merged rows from listing
# "Munich" and "München" side by side.
CITY = {
    "münchen": "Munich", "muenchen": "Munich",
    "köln": "Cologne", "koeln": "Cologne",
    "nürnberg": "Nuremberg", "nuernberg": "Nuremberg",
    "hannover": "Hanover",
    "frankfurt am main": "Frankfurt", "frankfurt a. m.": "Frankfurt", "frankfurt/main": "Frankfurt",
    "dusseldorf": "Düsseldorf", "duesseldorf": "Düsseldorf",
    "braunschweig": "Brunswick",
}


def city_name(name):
    return CITY.get((name or "").strip().lower(), name)


def normalize_places(row):
    if row.get("cities_derived"):
        row["cities_derived"] = list(dict.fromkeys(city_name(c) for c in row["cities_derived"]))
    if row.get("locations_derived"):
        out = []
        for loc in row["locations_derived"]:
            head, sep, rest = loc.partition(",")
            out.append(city_name(head) + sep + rest)
        row["locations_derived"] = list(dict.fromkeys(out))


DESC_MAX = 6000


def readable(row):
    """The description with its structure kept, for reading on the board and for
    pasting into a CV-tailoring prompt. strip_html above flattens it into sentences,
    which suits the rules but not a reader."""
    s = row.get("description_html") or row.get("description_text") or row.get("description") or ""
    s = re.sub(r"<\s*li[^>]*>", "\n• ", s, flags=re.I)
    s = re.sub(r"<\s*br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</?\s*(?:p|div|ul|ol|h\d|section|tr|table)[^>]*>", "\n\n", s, flags=re.I)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    s = s.replace("\xa0", " ")
    lines = [re.sub(r"[ \t\r\f\v]+", " ", l).strip() for l in s.split("\n")]
    s = "\n".join(lines)
    s = re.sub(r"\n•\s*\n+", "\n• ", s)           # a bullet whose text sat in a <p>
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    if len(s) > DESC_MAX:
        s = s[:DESC_MAX].rsplit(" ", 1)[0] + " …"
    return s


def description_of(row):
    return strip_html(row.get("description_html") or row.get("description_text")
                      or row.get("description") or "")


def snippet_german(text):
    """German level from a short extract. Silence proves nothing here, because the
    language line is usually further down the ad. So an extract can say "required" or
    "a plus", never "unmentioned"."""
    words = re.findall(r"[a-zäöüß]+", text.lower())
    de = sum(w in GERMAN_STOP for w in words)
    en = sum(w in ENGLISH_STOP for w in words)
    return german_level(text, "German" if de >= 5 and de > 2 * en else None)


def enrich(row):
    text = description_of(row)
    title = row.get("title") or ""
    full = f"{title}. {text}"
    normalize_places(row)
    if AGENCY_TEXT.search(text):
        row["agency"] = True
    desc = readable(row)
    if desc:
        row["desc"] = desc
    tech = find_skills(full, row.get("ai_key_skills"))
    if tech:
        row["tech"] = tech[:25]
    if text:
        lang = row.get("ai_job_language") or posting_language(text)
        g = snippet_german(text) if row.get("source") == "jooble" else german_level(text, lang)
        if g:
            row["german"] = g
        if not row.get("ai_experience_level"):
            hint = experience_hint(title, text)
            if hint:
                row["exp_hint"] = hint
    return row


def main():
    for path in sys.argv[1:]:
        rows = json.load(open(path, encoding="utf-8"))
        done = 0
        for row in rows:
            try:
                enrich(row)
                done += 1
            except Exception as e:   # one odd ad must not cost the run
                print(f"::warning::could not enrich {row.get('id')}: {e}")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False)
        g = {}
        for r in rows:
            g[r.get("german", "unknown")] = g.get(r.get("german", "unknown"), 0) + 1
        print(f"{path}: enriched {done}/{len(rows)}, german {g}")


if __name__ == "__main__":
    main()
