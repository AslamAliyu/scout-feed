#!/usr/bin/env python3
"""
scout_scan.py: pull every board in job-boards.csv (Greenhouse, Lever, Ashby), keep postings
first published inside the window, and drop clear fails in code. Survivors still need a full read.

  python3 scout_scan.py --hours 24 --mode us            # U.S. roles posted in the last 24 hours
  python3 scout_scan.py --hours 168 --mode intl         # roles abroad posted in the last 7 days
  python3 scout_scan.py --hours 6 --mode both --out candidates.json

The screen only removes clear fails (level, 3+ years, graduation window, TS/SCI or polygraph,
Security+, pay, location, remote, language, "no sponsorship"). Read every survivor in full and
judge it with your fit rules. Python 3.9+, standard library only.
"""
import argparse, csv, json, re, html, sys, time, collections, concurrent.futures as cf, urllib.request
from datetime import datetime, timezone, timedelta


UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36"}

def get(url, timeout=60):
    req = urllib.request.Request(url, headers=UA)
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except Exception as e:
            err = e
            time.sleep(2)
    raise err

def strip_html(s):
    s = html.unescape(s or "")
    s = re.sub(r"<(br|/p|/li|/h\d|/div)[^>]*>", "\n", s, flags=re.I)
    s = re.sub(r"<li[^>]*>", "\n- ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\xa0]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()

def pull(board):
    ats, token = board
    out = []
    if ats == "greenhouse":
        d = get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true")
        for j in d.get("jobs", []):
            out.append(dict(ats=ats, board=token, id=str(j["id"]), title=j["title"],
                loc=(j.get("location") or {}).get("name", ""), remote=None,
                posted=j.get("first_published"), updated=j.get("updated_at"),
                url=j.get("absolute_url"), text=strip_html(j.get("content", "")), pay=None,
                company=j.get("company_name") or token))
    elif ats == "lever":
        d = get(f"https://api.lever.co/v0/postings/{token}?mode=json")
        for j in d:
            cat = j.get("categories") or {}
            locs = cat.get("allLocations") or [cat.get("location", "")]
            text = (j.get("descriptionPlain") or "") + "\n"
            for l in j.get("lists", []):
                text += l.get("text", "") + "\n" + strip_html(l.get("content", "")) + "\n"
            text += j.get("additionalPlain") or ""
            sr = j.get("salaryRange") or {}
            pay = (sr.get("min"), sr.get("max")) if sr.get("min") and (sr.get("interval") or "").startswith("per-year") else None
            pay_cur = sr.get("currency") if pay else None
            out.append(dict(ats=ats, board=token, id=j["id"], title=j.get("text", ""),
                loc=" | ".join([x for x in locs if x]), remote=(j.get("workplaceType") == "remote"),
                posted=datetime.fromtimestamp(j["createdAt"]/1000, timezone.utc).isoformat(), updated=None,
                url=j.get("hostedUrl"), text=text, pay=pay, pay_cur=pay_cur, company=token))
    elif ats == "ashby":
        d = get(f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true")
        for j in d.get("jobs", []):
            if j.get("isListed") is False:
                continue
            locs = [j.get("location", "")] + [x.get("location", "") for x in j.get("secondaryLocations", []) or []]
            comp = j.get("compensation") or {}
            pay = None; pay_cur = None
            for c in comp.get("summaryComponents", []) or []:
                if c.get("compensationType") == "Salary" and c.get("interval", "").endswith("YEAR") and c.get("minValue"):
                    pay = (c.get("minValue"), c.get("maxValue")); pay_cur = c.get("currencyCode")
            out.append(dict(ats=ats, board=token, id=j["id"], title=j.get("title", ""),
                loc=" | ".join([x for x in locs if x]),
                remote=(j.get("workplaceType") == "Remote" or (j.get("isRemote") and j.get("workplaceType") not in ("Hybrid", "OnSite"))),
                posted=j.get("publishedAt"), updated=None, url=j.get("jobUrl"),
                text=(j.get("descriptionPlain") or "") + "\n" + (comp.get("compensationTierSummary") or ""),
                pay=pay, pay_cur=pay_cur, company=token))
    return out

# ---------- screen ----------
T1 = ["new york", "nyc", "brooklyn", "manhattan", "jersey city", "hoboken", "newark", "long island", "bethpage",
      "melville", "westchester", "white plains", "stamford", "greenwich"]
T2 = ["boston", "cambridge, ma", "lexington", "bedford, ma", "burlington, ma", "waltham", "massachusetts",
      "philadelphia", "king of prussia", "moorestown", "mount laurel", "washington, d", "washington d", "washington dc",
      "district of columbia", "arlington", "alexandria", "mclean", "reston", "herndon", "chantilly", "fairfax",
      "columbia, md", "laurel", "fort meade", "annapolis", "baltimore", "maryland", "virginia", "norfolk",
      "virginia beach", "hampton", "newport news", "charleston", "miami", "fort lauderdale", "tampa", "jacksonville",
      "melbourne, fl", "titusville", "cape canaveral", "space coast", "california", ", ca", "san francisco",
      "bay area", "palo alto", "menlo park", "mountain view", "sunnyvale", "san jose", "santa clara", "redwood city",
      "oakland", "berkeley", "san mateo", "foster city", "los angeles", "el segundo", "long beach", "torrance",
      "hawthorne", "irvine", "costa mesa", "orange county", "santa monica", "culver city", "san diego", "carlsbad",
      "seattle", "bellevue", "redmond", "kent, wa", "everett", "portland"]
T3 = ["austin", "chicago", "denver", "boulder", "atlanta", "dallas", "houston", "raleigh", "durham"]
SMALL = ["huntsville", "colorado springs", "san antonio", "dahlgren"]
FOREIGN = ["london", "united kingdom", " uk", "england", "canada", "toronto", "vancouver, bc", "british columbia",
           "india", "bangalore", "bengaluru", "hyderabad", "pune", "germany", "berlin", "munich", "paris", "france",
           "amsterdam", "netherlands", "dublin", "ireland", "singapore", "tokyo", "japan", "sydney", "melbourne, vic",
           "australia", "israel", "tel aviv", "mexico", "brazil", "poland", "warsaw", "spain", "madrid", "zurich",
           "switzerland", "sweden", "stockholm", "korea", "seoul", "taiwan", "hong kong", "china", "shanghai",
           "lisbon", "portugal", "romania", "ukraine", "argentina", "philippines", "dubai", "uae", "montreal",
           "copenhagen", "denmark", "norway", "oslo", "belgium", "austria", "vienna", "italy", "milan", "estonia",
           "czech", "prague", "new zealand", "auckland", "south africa", "nigeria", "kenya", "egypt"]

def loc_tier(loc):
    best = None
    for piece in re.split(r"\||;|/| or ", loc.lower()):
        p = " " + piece.strip()
        if any(f in p for f in FOREIGN):
            continue
        if any(k in p for k in T1): return 1
        if any(k in p for k in T2): best = min(best or 9, 2)
        elif any(k in p for k in T3): best = min(best or 9, 3)
        elif any(k in p for k in SMALL): best = min(best or 9, 4)
    return best

LANE_TITLE = re.compile(r"engineer|developer|software|\bswe\b|\bsde\b|forward deployed|deployment|solutions|implementation|"
    r"integration|applied ai|machine learning|\bml\b|\bai\b|data scien|analytics|product manager|program manager|\bapm\b|"
    r"quantitative developer|technology analyst|automation|controls|\bmes\b|scada|tools|technical", re.I)
BAD_TITLE = re.compile(r"\b(senior|sr\.?|staff|principal|lead|director|head|architect|vp|vice president|chief|intern|internship|"
    r"co-?op|apprentice|fellow|fellowship|phd|postdoc|manager,|mgr)\b|\b(II|III|IV|V)\b|\b(engineer|developer|scientist|analyst)\s*(2|3|4|5)\b|"
    r"\blevel\s*(2|3|4)\b|\b(l[3-7]|e[4-7]|p[3-6])\b", re.I)
NOT_LANE = re.compile(r"sales|account executive|account manager|recruit|marketing|legal|counsel|paralegal|accountant|accounting|"
    r"mechanical|electrical|\brf\b|propulsion|structures|thermal|stress|avionics hardware|pcb|asic|fpga|design verification|"
    r"analog|technician|machinist|welder|assembler|inspector|buyer|procurement|facilities|security officer|nurse|physician|"
    r"clinical|hardware engineer|manufacturing engineer|test engineer|quality engineer|process engineer|materials|chemical|"
    r"optical|antenna|gnc|guidance|flight software|embedded|firmware|kernel|compiler|gpu|silicon|chip|physical design|"
    r"site reliability|security engineer|offensive|red team|penetration|it support|help desk|desktop support|network engineer|"
    r"customer success manager|technical writer|designer|research scientist|research engineer|economist|actuar", re.I)
EARLY_PM = re.compile(r"associate|new grad|graduate|early career|entry|junior|\bapm\b|rotation|\bI\b|\b1\b", re.I)

def lines(text):
    return [l.strip() for l in re.split(r"\n|(?<=[.;])\s+", text) if l.strip()]

PREF = re.compile(r"prefer|nice to have|nice-to-have|bonus|plus\b|ideally|desired|a plus", re.I)


GRAD_FAIL = re.compile(r"(bachelor.?s|undergraduate)[^.\n]{0,60}within (the )?(last|past) (12|twelve) months|"
                       r"(graduat\w*|class of|degree completion|complete your degree|start(ing)? (full[- ]time|date|in))[^.\n]{0,70}"
                       r"(\b(december|dec|fall|winter)\s*2026\b|\b202[7-9]\b)|currently enrolled|currently pursuing|must be enrolled|"
                       r"returning to school|enrolled in (a|an) (bachelor|master|degree)", re.I)
CLEAR_FAIL = re.compile(r"(active|current)\s+(ts|top secret|ts/sci|ts\s*/\s*sci|ts-sci)\b|(ts/sci|ts\s*/\s*sci|top secret)[^.\n]{0,80}"
                        r"(required|is required|must have|must possess)|polygraph|full[- ]scope|\bci poly", re.I)
OBTAIN = re.compile(r"ability to obtain|able to obtain|eligib|obtain and maintain|willing(ness)? to obtain|must be able to obtain", re.I)
SECPLUS = re.compile(r"(security\+|8570|8140)[^.\n]{0,80}(required|must)", re.I)
CLEARANCE = re.compile(r"\bsecret\b|security clearance|clearance", re.I)
US_PERSON = re.compile(r"u\.?s\.? person|us citizen|u\.s\. citizen|united states citizen|\bitar\b|export control", re.I)

def parse_pay(text):
    for m in re.finditer(r"\$\s?(\d{2,3}(?:,\d{3})|\d{2,3}(?:\.\d)?\s?[kK])\s*(?:usd)?\s*(?:-|–|—|to)\s*\$?\s?(\d{2,3}(?:,\d{3})|\d{2,3}(?:\.\d)?\s?[kK])", text):
        def v(s):
            s = s.replace(",", "").replace(" ", "")
            return float(s[:-1]) * 1000 if s[-1] in "kK" else float(s)
        a, b = v(m.group(1)), v(m.group(2))
        if 40000 <= a <= 600000 and a <= b <= 900000:
            return (a, b)
    return None

def screen_us(j):
    t = j["title"]
    if not LANE_TITLE.search(t) or NOT_LANE.search(t):
        return "not a lane"
    if BAD_TITLE.search(t):
        if re.search(r"(product|program|project) manager", t, re.I) and EARLY_PM.search(t) and not re.search(r"senior|sr\.?|staff|principal|lead|director", t, re.I):
            pass
        else:
            return "level (title)"
    if re.search(r"(product|program|project) manager", t, re.I) and not EARLY_PM.search(t):
        return "level (title)"
    if re.search(r"\bmanager\b", t, re.I) and not re.search(r"(product|program|project) manager", t, re.I):
        return "level (title)"
    tier = loc_tier(j["loc"])
    text = j["text"]
    cleared = bool(CLEARANCE.search(text)) or bool(US_PERSON.search(text))
    if tier is None or (tier == 4 and not cleared):
        return "location"
    if j.get("remote"):
        return "remote"
    j["tier"] = tier
    y, ev = years_required(text)
    j["years"], j["years_ev"] = y, ev
    if y >= 3:
        return "years 3+"
    g = GRAD_FAIL.search(text)
    if g:
        j["grad_ev"] = g.group(0)[:120]
        return "graduation/enrollment"
    for l in lines(text):
        if CLEAR_FAIL.search(l) and not OBTAIN.search(l):
            j["clear_ev"] = l[:160]
            return "TS/SCI or poly at start"
        if SECPLUS.search(l):
            j["clear_ev"] = l[:160]
            return "Security+ at start"
    pay = j["pay"] or parse_pay(text)
    j["pay"] = pay
    if pay:
        lo, hi = pay
        if lo < 80000 or (lo + hi) / 2 < 100000:
            return "pay"
    j["needs_clearance"] = bool(CLEARANCE.search(text))
    j["us_person_only"] = bool(US_PERSON.search(text)) and not j["needs_clearance"]
    return None




CITY = {  # city or country keyword -> country
 "united kingdom":"UK"," uk":"UK","england":"UK","scotland":"UK","wales":"UK","london":"UK","manchester":"UK","edinburgh":"UK",
 "cambridge, uk":"UK","cambridge, england":"UK","oxford":"UK","bristol":"UK","belfast":"UK","cardiff":"UK","leeds":"UK","glasgow":"UK","reading, uk":"UK",
 "ireland":"Ireland","dublin":"Ireland","cork":"Ireland","galway":"Ireland",
 "netherlands":"Netherlands","amsterdam":"Netherlands","rotterdam":"Netherlands","utrecht":"Netherlands","the hague":"Netherlands","eindhoven":"Netherlands","delft":"Netherlands",
 "belgium":"Belgium","brussels":"Belgium","antwerp":"Belgium","luxembourg":"Luxembourg",
 "france":"France","paris":"France","lyon":"France","nantes":"France","toulouse":"France","bordeaux":"France","lille":"France",
 "germany":"Germany","berlin":"Germany","munich":"Germany","münchen":"Germany","hamburg":"Germany","frankfurt":"Germany","cologne":"Germany","stuttgart":"Germany","düsseldorf":"Germany","dusseldorf":"Germany",
 "switzerland":"Switzerland","zurich":"Switzerland","zürich":"Switzerland","geneva":"Switzerland","lausanne":"Switzerland","zug":"Switzerland","basel":"Switzerland",
 "austria":"Austria","vienna":"Austria","wien":"Austria",
 "spain":"Spain","madrid":"Spain","barcelona":"Spain","valencia":"Spain","malaga":"Spain","málaga":"Spain",
 "portugal":"Portugal","lisbon":"Portugal","porto":"Portugal","italy":"Italy","milan":"Italy","rome":"Italy","turin":"Italy",
 "denmark":"Denmark","copenhagen":"Denmark","aarhus":"Denmark","sweden":"Sweden","stockholm":"Sweden","gothenburg":"Sweden","malmö":"Sweden","malmo":"Sweden",
 "norway":"Norway","oslo":"Norway","finland":"Finland","helsinki":"Finland","espoo":"Finland","estonia":"Estonia","tallinn":"Estonia",
 "poland":"Poland","warsaw":"Poland","krakow":"Poland","kraków":"Poland","wroclaw":"Poland","czech":"Czechia","prague":"Czechia","brno":"Czechia",
 "romania":"Romania","bucharest":"Romania","greece":"Greece","athens":"Greece","hungary":"Hungary","budapest":"Hungary","lithuania":"Lithuania","vilnius":"Lithuania",
 "canada":"Canada","toronto":"Canada","vancouver, bc":"Canada","vancouver, british":"Canada","british columbia":"Canada","montreal":"Canada","montréal":"Canada","ottawa":"Canada","waterloo, on":"Canada","calgary":"Canada","edmonton":"Canada","ontario":"Canada","quebec":"Canada",
 "australia":"Australia","sydney":"Australia","melbourne, vic":"Australia","melbourne, australia":"Australia","brisbane":"Australia","perth":"Australia","canberra":"Australia","adelaide":"Australia",
 "new zealand":"New Zealand","auckland":"New Zealand","wellington":"New Zealand","christchurch":"New Zealand",
 "singapore":"Singapore","japan":"Japan","tokyo":"Japan","osaka":"Japan","kyoto":"Japan","fukuoka":"Japan","okinawa":"Japan","yokosuka":"Japan",
 "korea":"South Korea","seoul":"South Korea","busan":"South Korea","pyeongtaek":"South Korea","taiwan":"Taiwan","taipei":"Taiwan","hong kong":"Hong Kong",
 "united arab emirates":"UAE","uae":"UAE","dubai":"UAE","abu dhabi":"UAE","saudi":"Saudi Arabia","riyadh":"Saudi Arabia","qatar":"Qatar","doha":"Qatar","bahrain":"Bahrain",
 "israel":"Israel","tel aviv":"Israel","india":"India","bangalore":"India","bengaluru":"India","hyderabad":"India","pune":"India","mumbai":"India","delhi":"India","gurgaon":"India","gurugram":"India","noida":"India","chennai":"India",
 "mexico":"Mexico","brazil":"Brazil","são paulo":"Brazil","sao paulo":"Brazil","argentina":"Argentina","buenos aires":"Argentina","colombia":"Colombia","bogota":"Colombia","bogotá":"Colombia","chile":"Chile","santiago":"Chile",
 "china":"China","shanghai":"China","beijing":"China","shenzhen":"China","philippines":"Philippines","manila":"Philippines","vietnam":"Vietnam","indonesia":"Indonesia","jakarta":"Indonesia","malaysia":"Malaysia","kuala lumpur":"Malaysia","thailand":"Thailand","bangkok":"Thailand",
 "south africa":"South Africa","cape town":"South Africa","nigeria":"Nigeria","lagos":"Nigeria","kenya":"Kenya","nairobi":"Kenya","egypt":"Egypt","cairo":"Egypt","ukraine":"Ukraine","kyiv":"Ukraine","serbia":"Serbia","belgrade":"Serbia","turkey":"Turkey","istanbul":"Turkey","russia":"Russia",
}
US_MARK = re.compile(r"united states|\busa\b|, us\b|\bus-|remote - us|, (al|ak|az|ar|ca|co|ct|de|fl|ga|hi|id|il|in|ia|ks|ky|la|me|md|ma|mi|mn|ms|mo|mt|ne|nv|nh|nj|nm|ny|nc|nd|oh|ok|or|pa|ri|sc|sd|tn|tx|ut|vt|va|wa|wv|wi|wy|dc)\b", re.I)
# Countries out of scope for this search.
EXCLUDE = {"India","Mexico","Brazil","Argentina","Colombia","Chile","China","Philippines","Vietnam","Indonesia","Malaysia","Thailand",
           "South Africa","Nigeria","Kenya","Egypt","Ukraine","Serbia","Turkey","Russia","Romania","Hungary","Greece","Lithuania","Saudi Arabia"}
FLAG = {"Germany","Austria","Finland"}  # included, with a note in the report

def countries(loc):
    out = []
    for piece in re.split(r"\||;| / | or |\)|\(", loc or ""):
        p = " " + piece.strip().lower()
        if not p.strip(): continue
        if US_MARK.search(p): continue
        for k, c in CITY.items():
            if k in p:
                out.append(c); break
    return out

WORDNUM = {"one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"seven":7,"eight":8,"nine":9,"ten":10}
PREF = re.compile(r"prefer|nice to have|nice-to-have|bonus|\bplus\b|ideally|desired|a plus|advantage|beneficial", re.I)
YRS = re.compile(r"(?:at least|minimum of|min\.?|over)?\s*(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?(?:or more\s*)?(?:years|yrs)\b(?!\s*old)", re.I)
def years_required(text):
    worst, ev, in_pref = 0, "", False
    for l in lines(text):
        low = l.lower()
        if re.match(r"^(preferred|nice to have|bonus|desired|pluses|preferred qualifications|what would be nice|it would be great|extra credit)", low): in_pref = True
        elif re.match(r"^(requirements|required|minimum|basic qualifications|qualifications|what you.ll need|you have|about you|what we.re looking for|who you are|you should|must have)", low): in_pref = False
        if in_pref or PREF.search(l): continue
        if re.search(r"\b(spent|founded|ago|every|sabbatical|anniversary|tenure|history|old)\b", low): continue
        if re.search(r"(company|we|our team|founded|history|for over|in business|years of (growth|operation|history))", low) and not re.search(r"experience|you", low): continue
        for m in YRS.finditer(low):
            g = m.group(1); n = WORDNUM.get(g, None) or int(g) if not g.isdigit() else int(g)
            if 1 <= n <= 20 and n > worst: worst, ev = n, l[:170]
    return worst, ev

NOT_LANE2 = re.compile(r"business developer|business development|account|sales|commercial solution|gestionnaire|magazziniere|warehouse|sanitation", re.I)
LANGS = r"german|french|dutch|japanese|korean|mandarin|chinese|spanish|italian|portuguese|swedish|danish|norwegian|finnish|polish|arabic|hebrew|cantonese|czech|flemish"
LANG_REQ = re.compile(rf"((fluent|fluency|native|proficien\w*|business[- ]level|professional (working )?(level|proficiency)|excellent|strong|working knowledge|command)\W+(\w+\W+){{0,4}}({LANGS}))|(({LANGS})\W+(\w+\W+){{0,3}}(is )?(required|mandatory|is a must|essential|fluency|fluent|native|speaking))|jlpt\s*n[12]", re.I)
def language_fail(text):
    for l in lines(text):
        if LANG_REQ.search(l) and not PREF.search(l) and not re.search(r"english", l, re.I) or (LANG_REQ.search(l) and re.search(r"(and|&)\s*(fluent|native)?\s*(in )?english|english and", l, re.I) and not PREF.search(l)):
            if re.search(r"not required|no .{0,15}required|is not a requirement|not necessary|don.t need", l, re.I): continue
            return l[:170]
    return None

SPON_YES = re.compile(r"visa sponsorship (is )?(available|provided|offered|support)|(we|will|can|able to)\s+(\w+\s+){0,3}sponsor|sponsor(ship)?\s+(of\s+|for\s+)?(your\s+)?(work\s+)?(visa|permit)|relocation (support|assistance|package|help|allowance|bonus)|support (with|for|you with) (your )?(visa|relocation|immigration|work permit)|visa (support|assistance|application)|immigration (support|assistance)|help (you )?relocate|relocat\w+ (and|&) visa|visa (and|&) relocation|sponsorship (is )?available|highly skilled migrant|kennismigrant|skilled worker visa|we (offer|provide) (full )?relocation|relocation (is|will be) (offered|provided|supported)", re.I)
SPON_NO = re.compile(r"(not|unable to|cannot|can.t|won.t|will not|do not|does not|is not able to|are not able to)\s+(\w+\s+){0,3}(sponsor|provide (visa )?sponsorship|offer (visa )?sponsorship|support (visa|work permit))|without (the need for |requiring )?(current or future )?(visa |employer )?sponsorship|no (visa |work permit )?sponsorship|sponsorship (is |will )?not (be )?(available|offered|provided|possible)|must (already )?(have|hold|possess) (the |a |an |valid )?(full |existing |current |unrestricted )?(right|authori[sz]ation|eligibility|permit|work permit|visa) to work|existing (right|authori[sz]ation) to work|must be (legally )?(eligible|authori[sz]ed) to work in (the uk|canada|australia|singapore|japan|ireland|the netherlands|germany|france|the eu)|eu (citizenship|passport) required|(citizen|permanent resident)s? only", re.I)
def sponsorship(text):
    yes = [l[:200] for l in lines(text) if SPON_YES.search(l)]
    no = [l[:200] for l in lines(text) if SPON_NO.search(l)]
    if no: return "no", no[0]
    if yes: return "yes", yes[0]
    return "unknown", ""

CUR = [("£","GBP"),("€","EUR"),("CHF","CHF"),("S$","SGD"),("SGD","SGD"),("CA$","CAD"),("C$","CAD"),("CAD","CAD"),("A$","AUD"),("AUD","AUD"),("NZ$","NZD"),("NZD","NZD"),("HK$","HKD"),("HKD","HKD"),("AED","AED"),("¥","JPY"),("JPY","JPY"),("SEK","SEK"),("DKK","DKK"),("NOK","NOK"),("PLN","PLN"),("EUR","EUR"),("GBP","GBP"),("US$","USD"),("USD","USD")]
# US dollars per unit, from ECB reference rates of 17 Nov 2026. Refresh monthly.
FX = {"EUR":1.0989,"USD":1.0,"AED":0.2723,"GBP":1.3191,"CHF":1.1902,"SEK":0.0989,"DKK":0.1470,"NOK":0.1039,"PLN":0.2495,
      "CZK":0.0451,"AUD":0.6735,"CAD":0.6998,"HKD":0.1275,"ILS":0.3080,"KRW":0.000748,"NZD":0.5499,"SGD":0.7759,"JPY":0.006278}
NUM = r"(\d{1,3}(?:[,.\s]\d{3})+|\d+(?:\.\d+)?\s?[kKmM]?)"
def parse_pay_intl(text, ashby_pay=None, ashby_cur=None):
    if ashby_pay and ashby_cur:
        return ashby_pay[0], ashby_pay[1], ashby_cur
    for sym, code in CUR:
        s = re.escape(sym)
        for m in re.finditer(rf"{s}\s?{NUM}\s*(?:{s})?\s*(?:-|–|—|to)\s*(?:{s})?\s?{NUM}", text):
            def v(x):
                x = x.strip().replace(" ", "")
                mult = 1
                if x[-1] in "kK": mult, x = 1000, x[:-1]
                elif x[-1] in "mM": mult, x = 1_000_000, x[:-1]
                x = re.sub(r"[,.](?=\d{3}\b)", "", x)
                try: return float(x) * mult
                except: return None
            a, b = v(m.group(1)), v(m.group(2))
            if a and b and a <= b:
                if code == "JPY" and a < 1_000_000: continue
                if code != "JPY" and not (15000 <= a <= 3_000_000): continue
                return a, b, code
    return None

def to_usd(v, cur):
    if cur == "USD": return v
    r = FX.get(cur)
    return v * r if r else None

def screen_intl(j):
    t = j["title"]
    if j.get("remote") or (re.search(r"\bremote\b", j["loc"] or "", re.I) and not re.search(r"hybrid|office|on-?site", (j["loc"] or ""), re.I)): return "remote only"
    cs = countries(j["loc"])
    if not cs: return "US or unknown location"
    ok = [c for c in cs if c not in EXCLUDE]
    if not ok: return "country out of scope"
    j["countries"] = sorted(set(ok))
    p = j["posted"]
    try: pd = datetime.fromisoformat(p.replace("Z", "+00:00")) if p else None
    except Exception: pd = None
    if not pd or pd < CUT: return "posted before the window"
    j["posted_date"] = pd.date().isoformat()
    if (not LANE_TITLE.search(t) and not re.search(r"graduate program|technology consultant|associate technology", t, re.I)) or NOT_LANE.search(t) or NOT_LANE2.search(t): return "not a lane"
    if BAD_TITLE.search(t) and not (re.search(r"(product|program) manager", t, re.I) and EARLY_PM.search(t) and not re.search(r"senior|sr\.?|staff|principal|lead|director", t, re.I)):
        return "level (title)"
    if re.search(r"(product|program|project) manager", t, re.I) and not EARLY_PM.search(t): return "level (title)"
    if re.search(r"\bmanager\b", t, re.I) and not re.search(r"(product|program|project) manager", t, re.I): return "level (title)"
    text = j["text"]
    y, ev = years_required(text); j["years"], j["years_ev"] = y, ev
    if y >= 3: return "years 3+"
    g = GRAD_FAIL.search(text)
    if g: j["grad_ev"] = g.group(0)[:120]; return "graduation/enrollment"
    for l in lines(text):
        if CLEAR_FAIL.search(l) and not OBTAIN.search(l): return "TS/SCI or poly"
        if SECPLUS.search(l): return "Security+ at start"
    lf = language_fail(text)
    if lf: j["lang_ev"] = lf; return "language"
    s, sev = sponsorship(text); j["spon"], j["spon_ev"] = s, sev
    if s == "no": return "says no sponsorship"
    pay = parse_pay_intl(text, j.get("pay") if j.get("pay_cur") else None, j.get("pay_cur"))
    j["pay_local"] = pay
    if pay:
        lo_usd = to_usd(pay[0], pay[2]); j["pay_lo_usd"] = lo_usd
        if lo_usd is not None and lo_usd < 80000: return "pay under US$80k"
    return None



def load_boards(path):
    with open(path, newline="") as f:
        return [(r["ats"], r["token"]) for r in csv.DictReader(f)]

def posted_dt(j):
    p = j.get("posted")
    try:
        return datetime.fromisoformat(p.replace("Z", "+00:00")) if p else None
    except Exception:
        return None

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--boards", default="job-boards.csv")
    ap.add_argument("--hours", type=float, default=24, help="keep postings first published in the last N hours")
    ap.add_argument("--mode", choices=["us", "intl", "both"], default="us")
    ap.add_argument("--out", default="candidates.json")
    a = ap.parse_args()
    CUT = datetime.now(timezone.utc) - timedelta(hours=a.hours)
    globals()['CUT'] = CUT
    boards = load_boards(a.boards)
    jobs, failed = [], []
    with cf.ThreadPoolExecutor(12) as ex:
        futs = {ex.submit(pull, b): b for b in boards}
        for f in cf.as_completed(futs):
            try:
                jobs += f.result()
            except Exception as e:
                failed.append(f"{futs[f][0]}:{futs[f][1]} ({str(e)[:60]})")
    seen, uniq = set(), []
    for j in jobs:
        k = j.get("url") or (j["board"], j["id"])
        if k in seen:
            continue
        seen.add(k); uniq.append(j)
    stats = collections.Counter(); out = []
    for j in uniq:
        pd = posted_dt(j)
        if not pd or pd < CUT:
            stats["posted before the window"] += 1; continue
        j["posted_date"] = pd.isoformat()
        reason = None
        is_abroad = bool(countries(j["loc"])) and loc_tier(j["loc"]) is None
        if a.mode == "us" or (a.mode == "both" and not is_abroad):
            reason = screen_us(j); j["region"] = "US"
        else:
            reason = screen_intl(j); j["region"] = "abroad"
        stats[reason or "SURVIVED"] += 1
        if reason is None:
            j["text"] = j["text"][:12000]
            out.append(j)
    out.sort(key=lambda j: (j.get("tier") or 5, j["posted_date"]), reverse=False)
    json.dump(out, open(a.out, "w"), indent=1, default=str)
    print(f"boards: {len(boards)}  failed: {len(failed)}")
    for x in failed[:10]: print("  failed:", x)
    print(f"postings pulled: {len(uniq)}  window: last {a.hours:g} hours  mode: {a.mode}")
    for k, v in stats.most_common(): print(f"  {k}: {v}")
    print(f"survivors written to {a.out}: {len(out)}")
