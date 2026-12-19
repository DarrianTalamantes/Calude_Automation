"""Filters (country, states, seniority), match scoring, and the already-applied check."""

import re
from pathlib import Path

# ---------------------------------------------------------------- locations

STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
    "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "DC": "District of Columbia", "PR": "Puerto Rico",
}
# Well-known US job hubs that boards often list without a state.
US_CITIES = {
    "san francisco": "California", "south san francisco": "California", "bay area": "California",
    "san diego": "California", "los angeles": "California", "palo alto": "California",
    "redwood city": "California", "menlo park": "California", "emeryville": "California",
    "berkeley": "California", "oakland": "California", "san carlos": "California", "brisbane": "California",
    "boston": "Massachusetts", "watertown": "Massachusetts", "somerville": "Massachusetts",
    "new york": "New York", "nyc": "New York", "brooklyn": "New York", "seattle": "Washington",
    "durham": "North Carolina", "raleigh": "North Carolina", "research triangle": "North Carolina",
    "rtp": "North Carolina", "chicago": "Illinois", "st. louis": "Missouri", "saint louis": "Missouri",
    "salt lake city": "Utah", "austin": "Texas", "houston": "Texas", "denver": "Colorado",
    "boulder": "Colorado", "philadelphia": "Pennsylvania", "pittsburgh": "Pennsylvania",
    "baltimore": "Maryland", "bethesda": "Maryland", "rockville": "Maryland", "gaithersburg": "Maryland",
    "washington, d.c.": "District of Columbia", "washington dc": "District of Columbia",
    "atlanta": "Georgia", "athens, ga": "Georgia", "madison": "Wisconsin", "minneapolis": "Minnesota",
    "portland": "Oregon", "ann arbor": "Michigan", "new haven": "Connecticut", "princeton": "New Jersey",
    "huntsville": "Alabama", "birmingham, al": "Alabama", "tuscaloosa": "Alabama",
    "baton rouge": "Louisiana", "new orleans": "Louisiana", "shreveport": "Louisiana",
}
FOREIGN = [
    "united kingdom", "uk", "england", "london", "oxford", "cambridge, uk", "scotland", "ireland",
    "dublin", "canada", "toronto", "montreal", "vancouver", "ontario", "quebec", "germany", "berlin",
    "munich", "france", "paris", "netherlands", "amsterdam", "switzerland", "zurich", "basel",
    "geneva", "belgium", "ghent", "denmark", "copenhagen", "sweden", "stockholm", "spain", "madrid",
    "barcelona", "italy", "milan", "israel", "tel aviv", "india", "bangalore", "bengaluru",
    "hyderabad", "china", "shanghai", "beijing", "singapore", "japan", "tokyo", "osaka", "korea",
    "seoul", "australia", "sydney", "melbourne", "new zealand", "brazil", "mexico", "argentina",
    "poland", "warsaw", "portugal", "lisbon", "austria", "vienna", "emea", "apac", "europe", "latam",
    "taiwan", "hong kong", "norway", "finland", "czech", "hungary", "romania", "south africa",
]
US_COUNTRY_CODES = {"us", "usa", "united states", "united states of america", "u.s.", "u.s.a."}

_STATE_NAME_RE = re.compile(r"\b(" + "|".join(sorted(map(re.escape, STATES.values()), key=len, reverse=True)) + r")\b", re.I)
_STATE_ABBR_RE = re.compile(r"(?:,\s*|\b(?:remote|hybrid)\s*[-–(]\s*)(" + "|".join(STATES) + r")\b(?![a-z])")
_US_RE = re.compile(r"\b(united states|usa|u\.s\.a?\.?|us)\b(?![a-z])", re.I)


def places(job):
    """Return (is_us, states) where is_us is True / False / None (unknown)."""
    loc = job.get("location") or ""
    low = loc.lower()
    states = {m.group(1).title() for m in _STATE_NAME_RE.finditer(loc)}
    states |= {STATES[m.group(1)] for m in _STATE_ABBR_RE.finditer(loc)}
    for city, state in US_CITIES.items():
        if re.search(rf"\b{re.escape(city)}\b", low):
            states.add(state)
    states = {"District of Columbia" if s.lower() == "district of columbia" else s for s in states}
    # "Washington" alone is usually the state; "Washington, DC" is caught above.
    if "District of Columbia" in states and re.search(r"washington,?\s*d\.?c", low) and \
            not re.search(r"washington state|, wa\b|seattle", low):
        states.discard("Washington")

    codes = {c.strip().lower() for c in job.get("countries") or [] if c}
    if codes & US_COUNTRY_CODES or states or _US_RE.search(loc):
        return True, states
    if codes:
        return False, states
    if any(re.search(rf"\b{re.escape(f)}\b", low) for f in FOREIGN):
        return False, states
    return None, states


# ---------------------------------------------------------------- seniority

SENIOR_RE = re.compile(
    r"\b(senior|sr\.?|principal|director|head of|head,|vp|vice president|chief|distinguished|"
    r"staff (?:scientist|engineer|bioinformatic\w*|computational\w*|data scientist|research scientist)|"
    r"executive|supervisory|research leader|lead(?! optimi| generation| discovery| identification)|manager of|"
    r"(?:bioinformatics|science|scientific|research|data science|lab|laboratory) manager)\b",
    re.I)


def is_senior(title):
    return bool(SENIOR_RE.search(title or ""))


def has_skip_word(title, words):
    low = (title or "").lower()
    return any(re.search(rf"\b{re.escape(w.lower())}", low) for w in words)


# ---------------------------------------------------------------- scoring

def _pattern(word):
    """Turn a profile word into a regex. 'genomic*' -> any ending; whole words only."""
    if word == "R":  # the R language: capital R standing alone, not R&D, R01, Ph.D.R
        return re.compile(r"(?<![\w&./'-])R(?![\w&'/-])(?!\.\w)")
    body = re.escape(word).replace(r"\*", r"\w*")
    tail = "" if word.endswith("*") else r"(?![\w-])"
    return re.compile(rf"(?<![\w-]){body}{tail}", re.I)


class Profile:
    def __init__(self, data):
        def compile_group(g):
            return {**g, "patterns": [_pattern(w) for w in g["match"]]}
        self.titles = [compile_group(g) for g in data["titles"]]
        self.skills = [compile_group(g) for g in data["skills"]]
        self.gaps = [compile_group(g) for g in data.get("gaps", [])]
        bl = data.get("below_level", {"weight": 0, "match": []})
        self.below = compile_group(bl)
        self.max_skill = data.get("skill_scoring", {}).get("max_skill_points", 55)

    @staticmethod
    def _hits(group, text):
        return any(p.search(text) for p in group["patterns"])


_YEARS_RE = re.compile(r"(\d{1,2})\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*)?\+?\s*years?", re.I)


def years_asked(text):
    """Years of experience a PhD candidate is asked for (None if not stated)."""
    phd_years, all_years = [], []
    for m in _YEARS_RE.finditer(text):
        n = int(m.group(1))
        if n > 25:
            continue
        window = text[max(0, m.start() - 120): m.end() + 80].lower()
        if "experience" not in window:
            continue
        all_years.append(n)
        before = text[max(0, m.start() - 60): m.start()].lower()
        after = text[m.end(): m.end() + 40].lower()
        if re.search(r"ph\.?\s?d", before) or re.search(r"ph\.?\s?d", after[:25]):
            phd_years.append(n)
    if phd_years:
        return min(phd_years)
    if all_years:
        return min(all_years)
    return None


def score(job, profile):
    """Add score, category hint, matched skills and gaps to a job. Returns the job."""
    title = job["title"]
    text = f"{title}\n{job['description']}"

    best, always_long = None, False
    for g in profile.titles:
        if profile._hits(g, title):
            if best is None or g["points"] > best["points"]:
                best = g
            always_long = always_long or g.get("always_long_shot", False)
    title_pts = best["points"] if best else 0

    matched, skill_pts = [], 0
    for g in profile.skills:
        if profile._hits(g, text):
            matched.append(g["label"])
            skill_pts += g["weight"]
    skill_pts = min(skill_pts, profile.max_skill)

    gaps, penalty = [], 0
    for g in profile.gaps:
        if profile._hits(g, text):
            gaps.append(g["label"])
            penalty += g["weight"]
    yrs = years_asked(job["description"]) if job["description"] else None
    if yrs is not None and yrs >= 3:
        gaps.append(f"Asks for {yrs}+ years")
        penalty += 15 if yrs >= 5 else 7
    if profile._hits(profile.below, title):
        gaps.append("Below PhD level")
        penalty += profile.below["weight"]
    if not job["full_text"]:
        # Only a summary is available, so fewer skills can be found: give a little benefit of the doubt.
        skill_pts = min(profile.max_skill, max(12, round(skill_pts * 1.3)))

    job["score"] = max(0, min(100, title_pts + skill_pts - penalty))
    job["title_group"] = best["label"] if best else ""
    job["long_shot_kind"] = always_long or bool(best and best.get("long_shot"))
    job["matched"] = matched
    job["gaps"] = gaps
    return job


# ---------------------------------------------------------------- already applied

def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _norm_url(u):
    u = (u or "").strip().lower()
    u = re.sub(r"^https?://(www\.)?", "", u)
    u = re.sub(r"[?#].*$", "", u)
    return u.rstrip("/")


class AppliedList:
    """Jobs in Applied_Jobs.xlsx (Sheet1 applications, Sheet2 follow-ups)."""

    def __init__(self, path: Path):
        self.urls, self.ids, self.names = set(), set(), []
        self.warning = ""
        if not path.exists():
            self.warning = f"{path.name} not found, so nothing was skipped as already applied."
            return
        try:
            import openpyxl
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        except PermissionError:
            self.warning = f"Could not read {path.name} (open in Excel?), so nothing was skipped as already applied."
            return
        from sources import url_ids
        for ws in wb.worksheets[:2]:
            for row in ws.iter_rows(min_row=2, values_only=True):
                name = row[0] if len(row) > 0 else None
                for cell in row[1:3] if len(row) > 1 else []:
                    if isinstance(cell, str) and cell.strip():
                        self.urls.add(_norm_url(cell))
                        self.ids |= url_ids(cell)
                if isinstance(name, str) and name.strip():
                    self.names.append(_norm(name))
        wb.close()

    def contains(self, job):
        if _norm_url(job["url"]) in self.urls:
            return True
        if {i for i in job["ids"] if i} & self.ids:
            return True
        title = _norm(job["title"])
        company_words = [w for w in _norm(job["company"]).split() if len(w) > 2][:1]
        if title and company_words:
            for name in self.names:
                if title in name and company_words[0] in name:
                    return True
        return False


def dedupe_key(job):
    return f"{_norm(job['company'])[:20]}|{_norm(job['title'])}"
