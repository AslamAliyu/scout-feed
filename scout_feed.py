#!/usr/bin/env python3
"""
scout_feed.py: build a small, fetch-friendly job feed for an AI job scout that cannot reach job APIs itself.

Pulls public job sources, drops clear fails with scout_scan.py's screens, and writes:
  feed/manifest.json      start here: when it ran, what each source returned, and the index files to read
  feed/index-*.json       compact lists of surviving postings, each file under 80 KB
  feed/jobs/<key>.txt     one file per posting with the full requirements text, under 20 KB each

Sources: Greenhouse, Lever and Ashby boards in job-boards.csv; amazon.jobs; ClearanceJobs keyword search;
MyCareersFuture (Singapore); this month's Hacker News "Who is hiring" thread (leads only); USAJOBS when the
USAJOBS_KEY and USAJOBS_EMAIL environment variables are set.

Python 3.9+, standard library only.  Run:  python3 scout_feed.py
"""
import concurrent.futures as cf, csv, html, json, os, re, shutil, time, urllib.parse, urllib.request, collections
from datetime import datetime, timezone, timedelta
import scout_scan as ss

NOW = datetime.now(timezone.utc)
US_HOURS = 72          # U.S. postings first published in the last 72 hours (covers weekends)
ABROAD_HOURS = 168     # postings abroad: last 7 days
OUT = "feed"
MAX_INDEX_BYTES = 80_000
MAX_JOB_CHARS = 15_000
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
status = {}

def fetch(url, data=None, headers=None, timeout=40, as_json=True):
    h = dict(UA); h.update(headers or {})
    last = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=timeout) as r:
                b = r.read()
                return json.loads(b) if as_json else b.decode("utf-8", "ignore")
        except Exception as e:
            last = e; time.sleep(2)
    raise last

def iso(d): return d.astimezone(timezone.utc).isoformat()

def clean(s): return ss.strip_html(s or "")

# ---------- sources ----------
def src_ats():
    boards = ss.load_boards("job-boards.csv")
    jobs, failed = [], []
    with cf.ThreadPoolExecutor(12) as ex:
        futs = {ex.submit(ss.pull, b): b for b in boards}
        for f in cf.as_completed(futs):
            try: jobs += f.result()
            except Exception as e: failed.append(f"{futs[f][0]}:{futs[f][1]}")
    for j in jobs: j["source"] = j["ats"]
    status["ats_boards"] = {"boards": len(boards), "failed": len(failed), "failed_list": failed[:20], "postings": len(jobs)}
    return jobs

AMZ_COUNTRIES = ["USA", "SGP", "LUX", "DEU", "SWE", "IRL", "NLD", "CHE", "DNK", "GBR", "ESP", "CAN"]
AMZ_QUERIES = ["software development engineer", "software engineer", "data engineer", "business intelligence engineer",
               "solutions architect", "forward deployed", "systems development engineer", "product manager", "program manager"]
def src_amazon():
    out, reqs, fails = {}, 0, 0
    for c in AMZ_COUNTRIES:
        for q in AMZ_QUERIES:
            u = "https://www.amazon.jobs/en/search.json?" + urllib.parse.urlencode(
                {"base_query": q, "normalized_country_code[]": c, "result_limit": 100, "offset": 0, "sort": "recent"}, doseq=True)
            try: d = fetch(u); reqs += 1
            except Exception: fails += 1; continue
            for j in d.get("jobs", []):
                try: pd = datetime.strptime(re.sub(r"\s+", " ", j["posted_date"]), "%B %d, %Y").replace(tzinfo=timezone.utc)
                except Exception: continue
                text = "\n".join([clean(j.get("description")), "BASIC QUALIFICATIONS\n" + clean(j.get("basic_qualifications")),
                                  "PREFERRED QUALIFICATIONS\n" + clean(j.get("preferred_qualifications"))])
                out[j["id_icims"]] = dict(ats="amazon", source="amazon", board="amazon", company="Amazon", id=j["id_icims"],
                    title=j["title"], loc=j.get("normalized_location") or j.get("location") or "", remote=False,
                    posted=iso(pd), updated=None, url="https://www.amazon.jobs" + j["job_path"], text=text, pay=None)
            time.sleep(0.4)
    status["amazon"] = {"requests": reqs, "failed": fails, "postings": len(out)}
    return list(out.values())

CJ_KEYWORDS = ["entry level software engineer", "associate software engineer", "junior software engineer",
               "software engineer early career", "junior software developer", "software developer", "data engineer junior",
               "python developer", "full stack developer", "AI engineer", "machine learning engineer",
               "forward deployed engineer", "industrial engineer", "systems engineer associate", "new grad",
               "software Germany", "software Japan", "software Korea", "software Italy", "software United Kingdom"]
DEC = json.JSONDecoder()
def cj_items(h):
    items = []
    for m in re.finditer(r'\{"id":\d+,"createdAt"', h):
        try: items.append(DEC.raw_decode(h, m.start())[0])
        except Exception: pass
    return items

def cj_description(job_id):
    h = fetch(f"https://www.clearancejobs.com/jobs/{job_id}", as_json=False)
    m = re.search(r'"description"\s*:\s*"((?:[^"\\]|\\.){200,})"', h)
    return clean(json.loads('"' + m.group(1) + '"')) if m else ""

def src_clearancejobs():
    found, pages, fails = {}, 0, 0
    for k in CJ_KEYWORDS:
        for p in (1, 2):
            u = "https://www.clearancejobs.com/jobs?" + urllib.parse.urlencode({"keywords": k}) + (f"&page={p}" if p > 1 else "")
            try: h = fetch(u, headers={"Accept": "text/html"}, as_json=False); pages += 1
            except Exception: fails += 1; continue
            for j in cj_items(h): found[j["id"]] = j
            time.sleep(0.8)
    keep = []
    cutoff = NOW - timedelta(hours=ABROAD_HOURS)
    for j in found.values():
        try: pd = datetime.fromisoformat(j["createdAt"].replace("Z", "+00:00"))
        except Exception: continue
        if pd < cutoff: continue
        cl = (j.get("clearance") or "").lower(); poly = (j.get("polygraph") or "").lower()
        if any(x in cl for x in ("top secret", "ts/sci", "sci")) or (poly and poly not in ("not specified", "none", "")): continue
        if ss.BAD_TITLE.search(j["jobName"]): continue
        m = re.match(r"(\d+)\+", j.get("careerLevel") or "")
        if m and int(m.group(1)) >= 3: continue
        keep.append((pd, j))
    keep.sort(key=lambda x: x[0], reverse=True)
    out, desc_fail = [], 0
    for pd, j in keep[:80]:
        try: d = cj_description(j["id"])
        except Exception: d = ""; desc_fail += 1
        time.sleep(0.8)
        locs = "; ".join(l.get("location", "") for l in j.get("locations", []) if l.get("location"))
        mn, mx = j.get("salaryMin"), j.get("salaryMax")
        out.append(dict(ats="clearancejobs", source="clearancejobs", board="clearancejobs", company=j.get("companyName", ""),
            id=str(j["id"]), title=j["jobName"], loc=locs, remote=False, posted=iso(pd), updated=j.get("updatedAt"),
            url=f"https://www.clearancejobs.com/jobs/{j['id']}",
            text=d + f"\nClearance listed: {j.get('clearance')}\nPolygraph: {j.get('polygraph')}\nCareer level: {j.get('careerLevel')}",
            pay=(mn, mx) if mn and mx else None, pay_cur="USD" if mn and mx else None))
    status["clearancejobs"] = {"pages": pages, "failed_pages": fails, "jobs_seen": len(found),
                               "kept_after_coarse_filter": len(keep), "descriptions_failed": desc_fail, "postings": len(out)}
    return out

MCF_KEYWORDS = ["software engineer", "software developer", "full stack", "backend engineer", "data engineer", "AI engineer",
                "machine learning engineer", "forward deployed", "solutions engineer", "associate product manager",
                "product manager", "integration engineer", "automation engineer", "analytics engineer", "agent engineer"]
def src_mcf():
    found, reqs, fails = {}, 0, 0
    cutoff = NOW - timedelta(hours=ABROAD_HOURS)
    for q in MCF_KEYWORDS:
        for p in range(3):
            u = "https://api.mycareersfuture.gov.sg/v2/jobs?" + urllib.parse.urlencode(
                {"search": q, "limit": 100, "page": p, "sortBy": "new_posting_date"})
            try: d = fetch(u); reqs += 1
            except Exception: fails += 1; break
            res = d.get("results", [])
            for r in res: found[r["uuid"]] = r
            if not res or res[-1]["metadata"]["createdAt"] < iso(cutoff): break
            time.sleep(0.3)
    out = []
    for r in found.values():
        try: pd = datetime.fromisoformat(r["metadata"]["createdAt"].replace("Z", "+00:00"))
        except Exception: continue
        if pd < cutoff: continue
        levels = ", ".join(p["position"] for p in r.get("positionLevels", []))
        if re.search(r"senior executive|senior management|middle management|\bmanager\b", levels, re.I): continue
        sal = r.get("salary") or {}
        typ = (sal.get("type") or {}).get("salaryType")
        mult = 12 if typ == "Monthly" else 1
        pay = (sal["minimum"] * mult, sal["maximum"] * mult) if sal.get("minimum") and sal.get("maximum") else None
        text = clean(r.get("description")) + (f"\nPosition levels: {levels}\nMinimum years of experience (MCF field): "
                                              f"{r.get('minimumYearsExperience')}\nMonthly pay (SGD): {sal.get('minimum')} - {sal.get('maximum')}")
        out.append(dict(ats="mycareersfuture", source="mycareersfuture", board="mycareersfuture",
            company=(r.get("postedCompany") or {}).get("name", ""), id=r["uuid"], title=r["title"], loc="Singapore",
            remote=False, posted=iso(pd), updated=None, url="https://www.mycareersfuture.gov.sg/job/" + r["uuid"],
            text=text, pay=pay, pay_cur="SGD" if pay else None, years_field=r.get("minimumYearsExperience")))
    status["mycareersfuture"] = {"requests": reqs, "failed": fails, "jobs_seen": len(found), "postings": len(out)}
    return out

def src_hn_leads():
    try:
        s = fetch("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=10")
        story = next(h for h in s["hits"] if "who is hiring" in h["title"].lower())
        c = fetch(f"https://hn.algolia.com/api/v1/search?tags=comment,story_{story['objectID']}&hitsPerPage=1000")
    except Exception:
        status["hn"] = {"ok": False}; return []
    leads = []
    for x in c.get("hits", []):
        if str(x.get("parent_id")) != story["objectID"]: continue
        t = html.unescape(re.sub(r"<[^>]+>", " ", x.get("comment_text") or ""))
        if not re.search(r"new york|nyc|brooklyn|manhattan|singapore|london|toronto", t, re.I): continue
        if not re.search(r"onsite|on-site|hybrid|in office|in-office", t, re.I): continue
        if not re.search(r"new grad|junior|entry|early.career|0-2|1\+ years|recent grad|associate|forward deployed|any level", t, re.I): continue
        leads.append({"posted": x["created_at"], "hn_url": f"https://news.ycombinator.com/item?id={x['objectID']}",
                      "first_line": re.sub(r"\s+", " ", t[:220])})
    status["hn"] = {"ok": True, "thread": story["title"], "leads": len(leads)}
    return leads

USA_KEYWORDS = ["software", "computer engineer", "information technology", "data scientist", "operations research", "industrial engineer"]
def src_usajobs():
    key, email = os.environ.get("USAJOBS_KEY"), os.environ.get("USAJOBS_EMAIL")
    if not key or not email:
        status["usajobs"] = {"ok": False, "note": "skipped: no USAJOBS_KEY / USAJOBS_EMAIL"}; return []
    out, fails = {}, 0
    for k in USA_KEYWORDS:
        u = "https://data.usajobs.gov/api/search?" + urllib.parse.urlencode({"Keyword": k, "DatePosted": 3, "ResultsPerPage": 250})
        try: d = fetch(u, headers={"Host": "data.usajobs.gov", "User-Agent": email, "Authorization-Key": key})
        except Exception: fails += 1; continue
        for item in d.get("SearchResult", {}).get("SearchResultItems", []):
            m = item["MatchedObjectDescriptor"]
            rem = (m.get("PositionRemuneration") or [{}])[0]
            try: lo, hi = float(rem.get("MinimumRange")), float(rem.get("MaximumRange"))
            except Exception: lo = hi = None
            det = (m.get("UserArea") or {}).get("Details") or {}
            text = "\n".join([m.get("QualificationSummary") or "", det.get("JobSummary") or "",
                              "\n".join(det.get("MajorDuties") or []), "Hiring paths: " + ", ".join(det.get("HiringPath") or []),
                              "Security clearance: " + str(det.get("SecurityClearance")), "Closes: " + str(m.get("ApplicationCloseDate"))])
            out[m["PositionID"]] = dict(ats="usajobs", source="usajobs", board="usajobs", company=m.get("OrganizationName", ""),
                id=m["PositionID"], title=m["PositionTitle"], loc=m.get("PositionLocationDisplay", ""), remote=False,
                posted=m.get("PublicationStartDate"), updated=None, url=m.get("PositionURI"), text=text,
                pay=(lo, hi) if lo and hi and rem.get("RateIntervalCode") == "PA" else None, federal=True)
        time.sleep(0.5)
    status["usajobs"] = {"ok": True, "failed": fails, "postings": len(out)}
    return list(out.values())

# ---------- screening ----------
def posted_dt(j):
    p = j.get("posted")
    if not p: return None
    try:
        d = datetime.fromisoformat(str(p).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception: return None

WD_CSV = "workday-boards.csv"   # one row per Workday tenant: company, tenant, wd number, site name

def wd_posted(s):
    """Workday gives relative dates: 'Posted Today', 'Posted Yesterday', 'Posted 3 Days Ago', 'Posted 30+ Days Ago'."""
    s = (s or "").lower()
    if "today" in s: return NOW
    if "yesterday" in s: return NOW - timedelta(days=1)
    m = re.search(r"(\d+)\s*day", s)
    if m and "+" not in s: return NOW - timedelta(days=int(m.group(1)))
    return None   # 30+ days or unknown format: outside any window

WD_PAGES = 25          # 25 pages x 20 = up to 500 postings listed per tenant
WD_DETAIL_CAP = 60     # full-text reads per tenant, only for titles that pass the level and lane screen

def wd_title_ok(title):
    """Title-only pre-check so we don't fetch details for senior, intern or off-lane roles."""
    j = {"title": title or "", "loc": "New York, NY", "text": "", "remote": False, "posted": None, "pay": None}
    return ss.screen_us(j) not in ("not a lane", "level (title)")

def wd_one(r):
    """Read one Workday tenant. Runs in its own thread, paced per tenant (each tenant is its own host)."""
    tenant, wd, site, company = r["tenant"].strip(), r["wd"].strip(), r["site"].strip(), r["company"].strip()
    host = f"{tenant}.wd{wd}.myworkdayjobs.com"
    base = f"https://{host}/wday/cxs/{tenant}/{site}"
    cut = NOW - timedelta(hours=ABROAD_HOURS)
    st = {"listed": 0, "total_reported": 0, "in_window": 0, "title_pass": 0, "read": 0, "failed": None}
    cand, total, quiet = [], 0, 0
    try:
        for page in range(WD_PAGES):
            time.sleep(2.5)                       # Workday rate-limits hard
            d = fetch(f"{base}/jobs", data=json.dumps({"appliedFacets": {}, "limit": 20, "offset": page * 20, "searchText": ""}).encode(),
                      headers={"Content-Type": "application/json"})
            posts = d.get("jobPostings", [])
            total = max(total, d.get("total") or 0)   # total arrives on page 1; later pages say 0
            st["listed"] += len(posts)
            hits = [(p, pd) for p in posts for pd in [wd_posted(p.get("postedOn"))] if pd and pd >= cut]
            cand += hits
            quiet = 0 if hits else quiet + 1
            if quiet >= 2 or len(posts) < 20 or (page + 1) * 20 >= min(total, 2000): break
        st["total_reported"] = total; st["in_window"] = len(cand)
        cand = [(p, pd) for p, pd in cand if wd_title_ok(p.get("title", ""))]
        st["title_pass"] = len(cand)
        out = []
        for p, pd in cand[:WD_DETAIL_CAP]:
            time.sleep(1.2)
            info = fetch(f"{base}{p['externalPath']}").get("jobPostingInfo", {})
            out.append(dict(ats="workday", source="workday", board=tenant, company=company,
                id=info.get("jobReqId") or p["externalPath"], title=info.get("title") or p.get("title", ""),
                loc=info.get("location") or p.get("locationsText", ""), remote=None, posted=iso(pd), updated=None,
                url=info.get("externalUrl") or f"https://{host}/en-US/{site}{p['externalPath']}",
                text=clean(info.get("jobDescription", "")), pay=None))
            st["read"] += 1
        return out, st
    except Exception as e:
        st["failed"] = str(e)[:120]
        return [], st

def src_workday():
    """Workday career sites: POST /wday/cxs/<tenant>/<site>/jobs lists postings; GET .../<site><externalPath> gives the full text."""
    rows = list(csv.DictReader(open(WD_CSV, newline="")))
    out = []
    with cf.ThreadPoolExecutor(6) as ex:
        futs = {ex.submit(wd_one, r): r["tenant"].strip() for r in rows}
        for f in cf.as_completed(futs):
            jobs, st = f.result()
            out += jobs
            status[f"workday:{futs[f]}"] = st
    return out


# ---------- company size (ranking only, never a gate) ----------
SIZE_CSV = "company-size.csv"
TIER_RANK = {"T1": 1, "T2": 2, "T3": 3, "T4": 4, "T5": 5, "TU": 6}
def norm(s): return re.sub(r"[^a-z0-9]", "", (s or "").lower())
def size_tier(n):
    if n is None: return "TU"
    return "T1" if n >= 10000 else "T2" if n >= 1000 else "T3" if n >= 500 else "T4" if n >= 200 else "T5"
def load_sizes():
    out = {}
    try:
        for r in csv.DictReader(open(SIZE_CSV, newline="")):
            n = int(r["employees"]) if (r.get("employees") or "").isdigit() else None
            rec = {"employees": n, "tier": size_tier(n), "status": r.get("status", "")}
            for a in [r["company"]] + (r.get("aliases") or "").split(";"):
                if norm(a): out[norm(a)] = rec
    except FileNotFoundError:
        pass
    return out
SIZES = load_sizes()

# ---------- Adzuna: free API, catch-all (needs ADZUNA_APP_ID and ADZUNA_APP_KEY) ----------
ADZ_QUERIES = ["entry level software engineer", "associate software engineer", "new grad software engineer",
               "forward deployed engineer", "solutions engineer", "associate product manager",
               "junior data engineer", "AI engineer entry level"]
STAFFING = re.compile(r"staffing|recruit|talent|workforce|manpower|robert half|randstad|adecco|kforce|insight global|apex systems|tek ?systems|jobot", re.I)

AGG_HOST = re.compile(r"adzuna|indeed|linkedin|glassdoor|ziprecruiter|monster|simplyhired|careerbuilder", re.I)
RESOLVE_CAP = 120      # employer-link lookups per run (each is one polite request)

def resolve_employer_url(u):
    """Follow Adzuna's redirect and return where it lands. Returns None if the page can't be reached."""
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=20) as r:
            final = r.geturl(); r.read(1)
        return final
    except Exception:
        return None

def direct_company_names():
    """Companies we already read directly (ATS boards and Workday). Adzuna copies of these are dropped."""
    names = {norm(t) for _, t in ss.load_boards("job-boards.csv")}
    try:
        names |= {norm(r["company"]) for r in csv.DictReader(open(WD_CSV, newline=""))}
    except FileNotFoundError:
        pass
    return names

LEADS = []
PROBE_CAP = 40   # new employers checked per run (Adzuna lists the most-advertised first)

def probe_get(url):
    """One attempt, short timeout: a missing board (404) should cost one request, not a retry pause."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=12) as r:
            return json.loads(r.read())
    except Exception:
        return None

def probe_boards(name):
    """Check whether an employer runs its own Greenhouse, Lever or Ashby board under a name-based slug.
    Returns (ats, slug) for the first board that really lists jobs, or None."""
    slugs = list(dict.fromkeys([norm(name), re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")]))
    for slug in slugs:
        if not slug: continue
        checks = [("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", lambda d: d.get("jobs")),
                  ("lever", f"https://api.lever.co/v0/postings/{slug}?mode=json", lambda d: isinstance(d, list) and d),
                  ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{slug}", lambda d: d.get("jobs"))]
        for ats, url, has_jobs in checks:
            time.sleep(0.3)
            d = probe_get(url)
            if d is not None and has_jobs(d): return (ats, slug)
    return None

def src_adzuna():
    """Adzuna is discovery only: it shows which employers are hiring. Each new employer is checked for its own
    Greenhouse, Lever or Ashby board, and that board is read directly. Adzuna's own postings are never published."""
    aid, akey = os.environ.get("ADZUNA_APP_ID"), os.environ.get("ADZUNA_APP_KEY")
    if not (aid and akey):
        status["adzuna"] = {"ok": False, "note": "skipped: no ADZUNA_APP_ID / ADZUNA_APP_KEY"}; return []
    direct = direct_company_names()
    names, calls, failed = {}, 0, 0
    for q in ADZ_QUERIES:
        for page in (1, 2):
            time.sleep(2.5)                      # Adzuna free tier: 25 calls a minute
            params = urllib.parse.urlencode({"app_id": aid, "app_key": akey, "results_per_page": 50, "what": q,
                                             "max_days_old": 3, "sort_by": "date", "content-type": "application/json"})
            try:
                d = fetch(f"https://api.adzuna.com/v1/api/jobs/us/search/{page}?{params}"); calls += 1
            except Exception:
                failed += 1; continue
            for r in d.get("results", []):
                comp = (r.get("company") or {}).get("display_name", "").strip()
                if not comp or STAFFING.search(comp): continue
                key = norm(comp)
                if key in direct: continue
                names.setdefault(key, {"name": comp, "count": 0}); names[key]["count"] += 1
    ranked = sorted(names.values(), key=lambda x: -x["count"])
    leads, jobs = [], []
    for c in ranked[:PROBE_CAP]:
        hit = probe_boards(c["name"])
        leads.append({"employer": c["name"], "adzuna_postings": c["count"], "board": f"{hit[0]}:{hit[1]}" if hit else None})
        if hit:
            for j in ss.pull(hit):
                j["company"] = c["name"]; j["source"] = hit[0]; j["via"] = "adzuna-discovered"
                jobs.append(j)
    status["adzuna"] = {"ok": failed == 0, "calls": calls, "failed_calls": failed, "employers_seen": len(names),
                        "probed": min(len(ranked), PROBE_CAP), "own_board_found": sum(1 for l in leads if l["board"]),
                        "postings_from_own_boards": len(jobs)}
    LEADS[:] = leads
    return jobs

def title_reason(t):
    """Title-level drops the screen misses: stacks you don't claim, levels above yours, non-engineering roles."""
    if re.search(r"c\+\+|\bjava\b|\bc#|\.net\b|golang|\brust\b", t or "", re.I): return "language not in your stack (title)"
    if re.search(r"mid[- ]level|experienced|attendant|technician", t or "", re.I): return "level or role (title)"
    if re.search(r"mechanism|fracture|structural|fuel system|energetic|propulsion|thermal|avionics hardware", t or "", re.I): return "hardware role (title)"
    return None

def screen_all(jobs):
    ss.CUT = NOW - timedelta(hours=ABROAD_HOURS)
    stats = collections.Counter(); keep = []; seen = set()
    for j in jobs:
        k = j.get("url") or (j["source"], j["id"])
        if k in seen: continue
        seen.add(k)
        pd = posted_dt(j)
        abroad = bool(ss.countries(j["loc"]))   # any foreign site makes it an abroad posting
        hours = ABROAD_HOURS if abroad else US_HOURS
        if not pd or pd < NOW - timedelta(hours=hours):
            stats["outside window"] += 1; continue
        if j.get("federal"):
            tier = ss.loc_tier(j["loc"])
            reason = None if tier and (not j["pay"] or j["pay"][1] >= 100000) else "federal: location or pay"
            j["tier"] = tier; j["region"] = "US"
        elif abroad:
            reason = ss.screen_intl(j); j["region"] = "abroad"
        else:
            reason = ss.screen_us(j); j["region"] = "US"
        reason = reason or title_reason(j["title"])
        j["posted_iso"] = iso(pd)
        stats[f"{j['region']}: {reason or 'SURVIVED'}"] += 1
        if reason is None:
            annotate(j); keep.append(j)
    return keep, stats


def annotate(j):
    """Rule-based fit score from the fit rules. It ranks postings that already passed the screen; it does not replace reading the link."""
    sz = SIZES.get(norm(j.get("company") or j["board"])) or {"employees": None, "tier": "TU", "status": "unconfirmed"}
    j["employees"], j["size_tier"], j["size_status"] = sz["employees"], sz["tier"], sz["status"]
    flags, score = [], 60
    if j.get("needs_clearance"): flags.append("needs clearance (you hold Secret)"); score += 5
    if j.get("us_person_only"): flags.append("U.S. person only")
    if j.get("pay") and j.get("region") == "US":
        lo, hi = j["pay"][0], j["pay"][1]
        flags.append(f"pay ${lo:,.0f}-${hi:,.0f}")
        score += 10 if (lo + hi) / 2 >= 100000 else -15
    else:
        flags.append("pay not posted")
    if j.get("years") is not None and j.get("years", 0) == 0: flags.append("years not stated")
    score += {1: 15, 2: 10, 3: 0}.get(j.get("tier"), 0)
    if j["size_tier"] in ("T1", "T2", "T3", "T4"): score += 10
    elif j["size_tier"] == "TU": score -= 5; flags.append("company size unconfirmed")
    if re.search(r"forward deployed|solutions|applied ai|ai engineer|software engineer|product manager|data engineer|integration|implementation|associate|new grad|entry", j["title"], re.I):
        score += 5
    j["fit_score"] = max(0, min(100, score))
    j["fit"] = "good" if score >= 75 else "possible" if score >= 60 else "weak"
    j["fit_flags"] = flags

def section(j):
    if j["region"] == "abroad": return "C-abroad"
    if j.get("federal") or j.get("needs_clearance") or j["source"] == "clearancejobs": return "A-cleared"
    if j.get("us_person_only"): return "A-us-person"
    return "B-open"

def slug(s): return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60]

def write_feed(keep, stats, leads):
    if os.path.isdir(OUT): shutil.rmtree(OUT)
    os.makedirs(OUT)
    with open(f"{OUT}/employer-leads.json", "w") as f: json.dump(LEADS, f, indent=1)
    entries = []
    for j in keep:
        key = f"{j['source']}-{slug(str(j['id']))}"
        pay = j.get("pay_local") or (list(j["pay"]) + [j.get("pay_cur") or "USD"] if j.get("pay") else None)
        e = {"key": key, "section": section(j), "source": j["source"], "company": j.get("company") or j["board"],
             "title": j["title"].strip(), "location": j["loc"][:120], "tier": j.get("tier"), "countries": j.get("countries"),
             "posted": j["posted_iso"], "pay": pay, "years_found": j.get("years"),
             "visa": j.get("spon"), "visa_quote": (j.get("spon_ev") or "")[:160] or None, "url": j["url"],
             "fit": j.get("fit"), "fit_score": j.get("fit_score"), "fit_flags": j.get("fit_flags"), "link": j.get("link", "direct"),
             "employees": j.get("employees"), "size_tier": j.get("size_tier"), "size_status": j.get("size_status")}
        entries.append({k: v for k, v in e.items() if v not in (None, "", [])})
    entries.sort(key=lambda e: e["posted"], reverse=True)          # newest first ...
    entries.sort(key=lambda e: (e["section"], -(e.get("fit_score") or 0), TIER_RANK.get(e.get("size_tier"), 6), e.get("tier") or 9))
    parts, cur = [], []
    def flush():
        if cur:
            name = f"index-{len(parts)+1}.json"
            with open(f"{OUT}/{name}", "w") as f: json.dump(cur, f, separators=(",", ":"))
            parts.append(name)
    for e in entries:
        trial = cur + [e]
        if len(json.dumps(trial, separators=(",", ":")).encode()) > MAX_INDEX_BYTES:
            flush(); cur = [e]
        else:
            cur = trial
    flush()
    with open(f"{OUT}/hn-leads.json", "w") as f: json.dump(leads[:150], f, indent=0)
    manifest = {"generated_at": iso(NOW), "us_window_hours": US_HOURS, "abroad_window_hours": ABROAD_HOURS,
                "counts": collections.Counter(e["section"] for e in entries), "index_files": parts,
                "hn_leads_file": "hn-leads.json", "sources": status, "screen": dict(stats),
                "note": "Survivors of a code screen only. Read each job file in full and judge it with the fit rules."}
    with open(f"{OUT}/manifest.json", "w") as f: json.dump(manifest, f, indent=1)
    return manifest

if __name__ == "__main__":
    t0 = time.time()
    jobs = []
    for fn in (src_ats, src_workday, src_adzuna, src_amazon, src_clearancejobs, src_mcf, src_usajobs):
        try: jobs += fn()
        except Exception as e: status[fn.__name__] = {"ok": False, "error": str(e)[:120]}
    leads = src_hn_leads()
    keep, stats = screen_all(jobs)
    m = write_feed(keep, stats, leads)
    print(json.dumps({"generated_at": m["generated_at"], "counts": m["counts"], "index_files": m["index_files"],
                      "sources": {k: {kk: vv for kk, vv in v.items() if kk != "failed_list"} for k, v in status.items()},
                      "seconds": round(time.time() - t0)}, indent=1))
