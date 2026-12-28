"""Fetch job postings from public job-board feeds and official APIs.

Every fetcher returns a list of job dicts with these keys:
    source, company, title, location, countries, work_type, salary, url, posted,
    description, full_text, ids
- countries: country names/codes the source states outright (may be empty).
- full_text: True when description is the whole posting, False when it is only a summary.
- ids: strings that identify the posting (used to spot jobs already in the tracker).

Only official APIs, public feeds and the public Zintellect catalog are used. Sites whose terms forbid automated searching
(LinkedIn, Indeed, Glassdoor) are not touched.
"""

import concurrent.futures as cf
import datetime as dt
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from scoring import STATES

USER_AGENT = "personal-job-finder/1.0 (single-user job search script)"
TIMEOUT = 25


class SourceError(Exception):
    pass


# ---------------------------------------------------------------- helpers

def fetch(url, headers=None, as_json=True, data=None):
    """Read a URL. With data (bytes), send it as a form POST."""
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        raise SourceError(f"HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SourceError(f"could not connect ({getattr(e, 'reason', e)})") from None
    if not as_json:
        return body
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        raise SourceError("reply was not JSON") from None


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section"}

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            self.parts.append("\n- ")
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(s):
    if not s:
        return ""
    if "&lt;" in s:  # Greenhouse sends escaped HTML
        s = html.unescape(s)
    p = _TextExtractor()
    p.feed(s)
    text = html.unescape("".join(p.parts)).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*", "\n\n", text)
    return text.strip()


def iso_date(value):
    """Turn the many date formats sources use into YYYY-MM-DD ('' if unknown)."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):  # Lever: milliseconds since 1970
        return dt.datetime.fromtimestamp(value / 1000, dt.timezone.utc).date().isoformat()
    s = str(value).strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z"):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return ""


_MONEY = r"\$\s?\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\$\s?\d{2,3}(?:\.\d)?\s?[kK]\b"
_SALARY_RE = re.compile(rf"({_MONEY})\s*(?:-|–|—|to)\s*(?:USD\s*)?({_MONEY})")


def salary_from_text(text):
    """Find a pay range like '$95,000 - $120,000' or '$95k-$120k' in a posting."""
    m = _SALARY_RE.search(text or "")
    if not m:
        return ""
    return f"{m.group(1).replace(' ', '')} - {m.group(2).replace(' ', '')}"


def money_range(lo, hi, interval=""):
    def fmt(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return ""
        return f"${v:,.0f}" if v else ""
    lo, hi = fmt(lo), fmt(hi)
    rng = f"{lo} - {hi}" if lo and hi and lo != hi else (lo or hi)
    if rng and interval:
        rng += f" {interval}"
    return rng


def work_type_from(*texts):
    blob = " ".join(t for t in texts if t).lower()
    if "hybrid" in blob:
        return "Hybrid"
    if "remote" in blob:
        return "Remote"
    if re.search(r"on-?site|in[- ]office|in[- ]person", blob):
        return "On-site"
    return ""


def url_ids(url):
    """Pull ids out of a job link: UUIDs and long numbers."""
    if not url:
        return set()
    ids = set(re.findall(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", url.lower()))
    ids |= set(re.findall(r"(?<!\d)\d{6,}(?!\d)", url))
    return ids


def make_job(**kw):
    job = dict(source="", company="", title="", location="", countries=[], work_type="",
               salary="", url="", posted="", description="", full_text=True, ids=set())
    job.update(kw)
    job["title"] = re.sub(r"\s+", " ", job["title"]).strip()
    job["ids"] = set(job["ids"]) | url_ids(job["url"])
    return job


# ---------------------------------------------------------------- company job boards

def greenhouse(company, slug):
    data = fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
    jobs = []
    for j in data.get("jobs", []):
        text = html_to_text(j.get("content", ""))
        loc = (j.get("location") or {}).get("name", "")
        offices = "; ".join(o.get("location") or o.get("name") or "" for o in j.get("offices") or [])
        jobs.append(make_job(
            source="Greenhouse", company=company, title=j.get("title", ""),
            location=loc or offices, work_type=work_type_from(loc, offices),
            salary=salary_from_text(text), url=j.get("absolute_url", ""),
            posted=iso_date(j.get("first_published") or j.get("updated_at")),
            description=text, ids={str(j.get("id", ""))}))
    return jobs


def lever(company, slug):
    data = fetch(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    jobs = []
    for j in data:
        cats = j.get("categories") or {}
        parts = [j.get("descriptionPlain", "")]
        for lst in j.get("lists") or []:
            parts.append(lst.get("text", ""))
            parts.append(html_to_text(lst.get("content", "")))
        parts.append(j.get("additionalPlain", ""))
        text = "\n\n".join(p for p in parts if p).strip()
        locs = cats.get("allLocations") or [cats.get("location", "")]
        sr = j.get("salaryRange") or {}
        salary = money_range(sr.get("min"), sr.get("max"),
                             {"per-year-salary": "", "per-hour-wage": "per hour"}.get(sr.get("interval"), ""))
        jobs.append(make_job(
            source="Lever", company=company, title=j.get("text", ""),
            location="; ".join(l for l in locs if l),
            countries=[j["country"]] if j.get("country") else [],
            work_type={"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site"}.get(
                j.get("workplaceType", ""), work_type_from(*locs)),
            salary=salary or salary_from_text(text), url=j.get("hostedUrl", ""),
            posted=iso_date(j.get("createdAt")), description=text, ids={j.get("id", "")}))
    return jobs


def ashby(company, slug):
    data = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
    jobs = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location", "")]
        countries = []
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        if addr.get("addressCountry"):
            countries.append(addr["addressCountry"])
        for s in j.get("secondaryLocations") or []:
            locs.append(s.get("location", ""))
            c = (((s.get("address") or {}).get("postalAddress") or {}).get("addressCountry"))
            if c:
                countries.append(c)
        text = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", ""))
        comp = j.get("compensation") or {}
        salary = comp.get("scrapeableCompensationSalarySummary") or comp.get("compensationTierSummary") or ""
        wt = {"Remote": "Remote", "Hybrid": "Hybrid", "OnSite": "On-site"}.get(j.get("workplaceType") or "", "")
        if not wt and j.get("isRemote"):
            wt = "Remote"
        jobs.append(make_job(
            source="Ashby", company=company, title=j.get("title", ""),
            location="; ".join(l for l in locs if l), countries=countries, work_type=wt,
            salary=salary or salary_from_text(text), url=j.get("jobUrl", ""),
            posted=iso_date(j.get("publishedAt")), description=text, ids={j.get("id", "")}))
    return jobs


BOARDS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby}


def probe_boards(slug):
    """For add-company: which boards have this slug, with how many jobs and a sample title."""
    found = []
    for board, url in (("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{slug}"),
                       ("lever", f"https://api.lever.co/v0/postings/{slug}?mode=json"),
                       ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{slug}")):
        try:
            data = fetch(url)
        except SourceError:
            continue
        if board == "greenhouse":
            try:
                jobs = fetch(url + "/jobs").get("jobs", [])
            except SourceError:
                continue
            found.append((board, data.get("name", ""), len(jobs), [j["title"] for j in jobs[:3]]))
        elif board == "lever" and isinstance(data, list):
            found.append((board, "", len(data), [j.get("text", "") for j in data[:3]]))
        elif board == "ashby" and isinstance(data, dict) and "jobs" in data:
            found.append((board, "", len(data["jobs"]), [j.get("title", "") for j in data["jobs"][:3]]))
    return found


# ---------------------------------------------------------------- keyword-search APIs

def usajobs(query, key, email, max_days_old=30):
    params = urllib.parse.urlencode({"Keyword": query, "ResultsPerPage": 250,
                                     "DatePosted": min(max_days_old, 60), "WhoMayApply": "public"})
    data = fetch(f"https://data.usajobs.gov/api/search?{params}",
                 headers={"Host": "data.usajobs.gov", "User-Agent": email, "Authorization-Key": key})
    jobs = []
    for item in data.get("SearchResult", {}).get("SearchResultItems", []):
        d = item.get("MatchedObjectDescriptor", {})
        det = (d.get("UserArea") or {}).get("Details") or {}
        pay = (d.get("PositionRemuneration") or [{}])[0]
        interval = {"PA": "", "PH": "per hour"}.get(pay.get("RateIntervalCode", ""), "")
        duties = det.get("MajorDuties") or []
        text = "\n\n".join(x for x in [
            det.get("JobSummary", ""),
            "Duties:\n" + "\n".join(f"- {x}" for x in duties) if duties else "",
            "Qualifications:\n" + d.get("QualificationSummary", "") if d.get("QualificationSummary") else "",
            "Education:\n" + det.get("Education", "") if det.get("Education") else "",
            "Who may apply: " + ((det.get("WhoMayApply") or {}).get("Name", "")),
        ] if x).strip()
        locs = d.get("PositionLocation") or []
        wt = "Remote" if det.get("RemoteIndicator") else ("Hybrid" if det.get("TeleworkEligible") else "")
        org = d.get("OrganizationName", "")
        dept = d.get("DepartmentName", "")
        jobs.append(make_job(
            source="USAJobs", company=f"{org} ({dept})" if dept and dept != org else org,
            title=d.get("PositionTitle", ""),
            location=d.get("PositionLocationDisplay", "") or "; ".join(l.get("LocationName", "") for l in locs),
            countries=[l.get("CountryCode", "") for l in locs if l.get("CountryCode")],
            work_type=wt, salary=money_range(pay.get("MinimumRange"), pay.get("MaximumRange"), interval),
            url=d.get("PositionURI", ""), posted=iso_date(d.get("PublicationStartDate")),
            description=text, full_text=True, ids={str(d.get("PositionID", ""))}))
    return jobs


def adzuna(query, app_id, app_key, max_days_old=30, pages=2):
    jobs = []
    for page in range(1, pages + 1):
        params = urllib.parse.urlencode({"app_id": app_id, "app_key": app_key, "what": query,
                                         "results_per_page": 50, "max_days_old": max_days_old,
                                         "content-type": "application/json"})
        data = fetch(f"https://api.adzuna.com/v1/api/jobs/us/search/{page}?{params}")
        results = data.get("results", [])
        for j in results:
            loc = j.get("location") or {}
            area = loc.get("area") or []
            salary = money_range(j.get("salary_min"), j.get("salary_max"))
            if salary and str(j.get("salary_is_predicted")) == "1":
                salary += " (Adzuna estimate)"
            text = html_to_text(j.get("description", ""))
            jobs.append(make_job(
                source="Adzuna", company=(j.get("company") or {}).get("display_name", ""),
                title=html_to_text(j.get("title", "")),
                location=", ".join(reversed(area[1:])) if len(area) > 1 else loc.get("display_name", ""),
                countries=["US"], work_type=work_type_from(j.get("title", ""), text),
                salary=salary or salary_from_text(text), url=j.get("redirect_url", ""),
                posted=iso_date(j.get("created")), description=text, full_text=False,
                ids={str(j.get("id", ""))}))
        if len(results) < 50:
            break
    return jobs


# ---------------------------------------------------------------- Zintellect

ZINTELLECT = "https://www.zintellect.com"
_ZIN_FIELD_RE = re.compile(
    r'<div class="[^"]*\bform-label">\s*<strong>([^<]*)</strong>\s*</div>\s*<div class="[^"]*">(.*?)'
    r'(?=<div class="form-group">|<div class="col-lg-3">|<div class="card|<div class="footer|\Z)', re.S)
_ZIN_PLACE_RE = re.compile(  # "Location: ... located in Ames, Iowa"
    r"(?i:\blocation)\b[^:\n]{0,40}:[^\n]*?\b((?:[A-Z][\w.'-]+ ){0,2}[A-Z][\w'-]+, (?:"
    + "|".join([*STATES.values(), *STATES]) + r"))\b")


def zintellect(queries):
    """Government fellowships and research appointments (ORISE / ORAU).

    One source for all the search words, because the same listing matches many of them
    and each one needs its own page read to get the full posting.
    """
    def catalog(q):
        form = urllib.parse.urlencode({"draw": 1, "start": 0, "length": 1000, "Keyword": q}).encode()
        return _fetch_retry(f"{ZINTELLECT}/Catalog/Index_DataTableResult", data=form).get("data") or []

    with cf.ThreadPoolExecutor(max_workers=4) as ex:  # go easy on the site
        rows = {row["referenceCode"]: row for found in ex.map(catalog, queries) for row in found}
        jobs = [j for j in ex.map(_zintellect_job, rows.values()) if j]
    if rows and not any(j["full_text"] for j in jobs):
        raise SourceError("listings were found but none of their pages could be read")
    return jobs


def _fetch_retry(url, **kw):
    """The site sometimes drops a connection, so try twice."""
    try:
        return fetch(url, **kw)
    except SourceError:
        return fetch(url, **kw)


def _zintellect_job(row):
    """One catalog row plus its page. None if a PhD holder cannot apply."""
    url = f"{ZINTELLECT}/Opportunity/Details/{urllib.parse.quote(row['referenceCode'])}"
    try:
        page = _fetch_retry(url, as_json=False).decode("utf-8", "replace")
    except SourceError:
        page = ""  # still list the job, from the catalog row alone
    fields = {html.unescape(k).strip(): html_to_text(v) for k, v in _ZIN_FIELD_RE.findall(page)}
    about = fields.get("Description", "")
    eligibility = fields.get("Eligibility Requirements", "")
    degree = re.search(r"Degree:\s*([^\n]+)", eligibility)
    if degree and "doctoral" not in degree.group(1).lower():
        return None
    deadline = fields.get("Application Deadline") or row.get("expirationDate") or ""
    order = ("Description", "Qualifications", "Eligibility Requirements", "How to Apply")
    text = "\n\n".join([f"Application deadline: {deadline or 'not listed'}"] +
                       [f"{k}:\n{fields[k]}" for k in order if fields.get(k)])
    location = row.get("location") or ""
    if not location:  # some listings only name the place in the text
        m = _ZIN_PLACE_RE.search(about)
        location = m.group(1) if m else ""
    pay = re.findall(r"\$[\d,]+", fields.get("Stipend", ""))
    salary = " - ".join(pay[:2]) + (" per month" if pay and "Monthly" in fields["Stipend"] else "")
    posted = re.sub(r"^(\d\d)-(\d\d)-(\d{4})$", r"\3-\1-\2", row.get("posted") or "")
    return make_job(
        source="Zintellect", company=fields.get("Organization") or "Zintellect", title=row.get("title", ""),
        location=location, work_type=work_type_from(row.get("title", ""), location),
        salary=salary or salary_from_text(about), url=url, posted=iso_date(posted), description=text,
        full_text=bool(about), ids={row["referenceCode"]})


# ---------------------------------------------------------------- RSS feeds

RSS_FEEDS = {
    "Science Careers": "https://jobs.sciencecareers.org/jobsrss/?keywords={q}&countrycode=US",
    "Nature Careers": "https://www.nature.com/naturecareers/jobsrss/?keywords={q}&countrycode=US",
}


def rss(feed_name, query):
    raw = fetch(RSS_FEEDS[feed_name].format(q=urllib.parse.quote_plus(query)), as_json=False)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise SourceError("feed was not valid RSS") from None
    jobs = []
    for item in root.iter("item"):
        full_title = (item.findtext("title") or "").strip()
        company, _, title = full_title.partition(": ")
        if not title:
            company, title = "", full_title
        lines = [l.strip() for l in (item.findtext("description") or "").splitlines() if l.strip()]
        # Layout: "<salary>:" / "<employer>:" / summary ... / "<location>"
        salary = lines[0].rstrip(":") if lines and lines[0].endswith(":") else ""
        location = lines[-1] if len(lines) >= 3 else ""
        summary = "\n".join(lines[2:-1]) if len(lines) >= 3 else "\n".join(lines)
        code = re.search(r"\(([A-Z]{2})\)$", location)  # feeds end the location with a country code
        countries = [code.group(1)] if code else []
        link = (item.findtext("link") or "").strip()
        link = re.sub(r"\?.*$", "", link)  # drop the RSS tracking parameters
        jobs.append(make_job(
            source=feed_name, company=company, title=title,
            location=re.sub(r"\s*\(US\)$", "", location), countries=countries,
            work_type=work_type_from(title, location, summary),
            salary=salary if re.search(r"\d", salary) else (salary_from_text(summary) or salary),
            url=link, posted=iso_date(item.findtext("pubDate")),
            description=html.unescape(summary), full_text=False))
    return jobs
