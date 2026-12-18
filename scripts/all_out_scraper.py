#!/usr/bin/env python3
import argparse
import hashlib
import json
import math
import random
import re
import shutil
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

from llm_skill_extractor import (
    DEFAULT_OLLAMA_MODEL,
    check_ollama_available,
    extract_job_intelligence,
    extract_skills_regex,
    get_roadmap_catalog,
)

# Output folder and target region
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent.parent / "data"
LOCATION = "Egypt"
COUNTRY_CODE = "EG"

"""-------------------------------------------------------------------------------------"""
"""Note: Linkedin patched the scrapping made by jobspy so there will be no details to it"""
"""-------------------------------------------------------------------------------------"""

# Flip these booleans to enable/disable platforms or link verification (CLI flags override if passed)
ENABLE_BAYT      = True
ENABLE_WUZZUF    = True
ENABLE_INDEED    = True
ENABLE_GOOGLE    = False  # Google Jobs currently not wotking (leave as it is now)
ENABLE_LINKEDIN  = True
ENABLE_GLASSDOOR = True


VERIFY_ACTIVE_LINKS = False  # Optional slow HTTP check; smart expiry (Wuzzuf live list + age) runs automatically
JOB_EXPIRY_DAYS = 35         # Auto-expire jobs older than N days (kept in jobs_data.json for analytics)

USE_LLM_EXTRACTION = True
OLLAMA_MODEL = DEFAULT_OLLAMA_MODEL
_LLM_ACTIVE = USE_LLM_EXTRACTION

# Specific tech titles for platforms that support deeper pagination
TECH_QUERIES = [
    "Software Engineer", "Backend Developer", "Frontend Developer", "Full Stack Developer",
    "Mobile Developer", "Android Developer", "iOS Developer", "React Developer",
    "Node.js Developer", "Python Developer", "Java Developer", ".NET Developer",
    "PHP Developer", "Flutter Developer", "Embedded Systems Engineer",
    "Data Analyst", "Data Scientist", "Data Engineer", "Business Intelligence",
    "Machine Learning Engineer", "AI Engineer", "NLP Engineer",
    "DevOps Engineer", "Cloud Engineer", "AWS Engineer", "Site Reliability Engineer",
    "Linux Administrator", "System Administrator", "Network Engineer",
    "Database Administrator", "IT Support",
    "Cybersecurity Engineer", "Information Security", "Penetration Tester",
    "UI UX Designer", "Product Manager", "Scrum Master", "Agile Coach",
    "QA Engineer", "Test Automation Engineer", "Software Tester",
    "IT Manager", "Technical Lead", "Solution Architect", "ERP Consultant",
    "CRM Developer", "Odoo Developer",
]

# Shorter list for stricter sites so we don't trigger rate limits / bans
BROAD_QUERIES = [
    "Software Engineer",
    "Data",
    "DevOps",
    "Cybersecurity",
    "UI UX",
    "IT Manager",
    "QA Engineer",
    "Mobile Developer",
]

ALL_PLATFORMS = ("wuzzuf", "indeed", "linkedin", "google", "glassdoor", "bayt")


def clean_val(val):
    # pandas gives NaN floats for missing cells, turn those into None for JSON
    if val is None:
        return None
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return None
    return val


def clean_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    text = re.sub(r"</?(?:li|p|h\d|div|section|ul)[^>]*>", "\n", raw_html)
    text = re.sub(r"<br\s*/?>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return "\n".join(line.strip() for line in text.split("\n") if line.strip())


def extract_skills(text: str, extra_skills=None) -> list:
    """Fixed boundary regex extractor (handles C++, C#, .NET, ASP.NET cleanly)."""
    return extract_skills_regex(text, extra_skills)


def extract_experience(text: str) -> dict:
    """
    Extracts realistic years of experience (0-20 min, up to 25 max).
    Prefers matches explicitly mentioning 'experience' first so company-age lines
    like 'Founded 60 years ago' or '130 years of heritage' are ignored.
    """
    if not text:
        return {"min": None, "max": None}

    def _valid_range(lo: int, hi: int) -> bool:
        return 0 <= lo <= hi <= 25 and lo <= 20

    def _valid_min(lo: int) -> bool:
        return 0 <= lo <= 20

    # 1) Explicit experience ranges ("3-5 years of experience", "experience: 2 to 4 yrs")
    for m in re.finditer(
        r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?(?:\w+\s+){0,3}?experience",
        text, re.IGNORECASE,
    ):
        lo, hi = int(m.group(1)), int(m.group(2))
        if _valid_range(lo, hi):
            return {"min": lo, "max": hi}

    # 2) Explicit experience minimum ("3+ years of experience", "minimum 2 years relevant experience")
    for m in re.finditer(
        r"(\d{1,2})\+?\s*(?:years?|yrs?)\s+(?:of\s+)?(?:\w+\s+){0,3}?experience",
        text, re.IGNORECASE,
    ):
        lo = int(m.group(1))
        if _valid_min(lo):
            return {"min": lo, "max": None}

    # 3) Fallback range without the word 'experience' ("3-5 years", "2 to 4 yrs")
    for m in re.finditer(
        r"(?<!\d)(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b",
        text, re.IGNORECASE,
    ):
        lo, hi = int(m.group(1)), int(m.group(2))
        if _valid_range(lo, hi):
            return {"min": lo, "max": hi}

    # 4) Fallback single minimum with '+' or 'at least'/'minimum' ("3+ years", "at least 2 years")
    for m in re.finditer(
        r"(?:(?:at\s+least|minimum(?:\s+of)?|min\.?)\s+(\d{1,2})\+?\s*(?:years?|yrs?)\b|(?<!\d)(\d{1,2})\+\s*(?:years?|yrs?)\b)",
        text, re.IGNORECASE,
    ):
        lo = int(m.group(1) or m.group(2))
        if _valid_min(lo):
            return {"min": lo, "max": None}

    return {"min": None, "max": None}


def extract_education(text: str) -> str:
    if not text:
        return "Unspecified"
    patterns = [
        (r"\b(?:phd|doctorate)\b", "PhD / Doctorate"),
        (r"\b(?:master\'?s?|msc|mba)\b", "Master's Degree"),
        (r"\b(?:bachelor\'?s?|bsc|bs|b\.a\.|b\.sc|b\.e\.|undergraduate)\b", "Bachelor's Degree"),
        (r"\b(?:diploma|associate degree)\b", "Diploma / Associate"),
        (r"\b(?:high school)\b", "High School"),
    ]
    for pattern, label in patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return label
    return "Unspecified"


def extract_seniority(title: str, board_level: str = "") -> str:
    """Word-boundary seniority classifier (avoids 'International'->Internship, 'Middleware'->Mid Level)."""
    t = (title or "").lower()
    if re.search(r"\b(?:intern|internship|trainee)\b", t):
        return "Internship"
    if re.search(r"\b(?:junior|jr\.?|fresh|entry(?:\s+level)?)\b", t):
        return "Entry Level"
    if re.search(r"\b(?:team\s+lead|tech\s+lead|lead|principal|staff)\b", t):
        return "Lead / Principal"
    if re.search(r"\b(?:senior|sr\.?)\b", t):
        return "Senior Level"
    if re.search(r"\b(?:mid(?:[\s-]+level)?|middle)\b", t):
        return "Mid Level"

    level = str(clean_val(board_level) or "").strip()
    if level and level.lower() not in ("none", "nan", "unspecified"):
        return level.title()
    return "Experienced"


def today_iso() -> str:
    return date.today().isoformat()


def parse_iso_date(value: str | None) -> date | None:
    text = (value or "").strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def normalize_iso_date_str(value: str | None) -> str:
    parsed = parse_iso_date(value)
    return parsed.isoformat() if parsed else ""


def normalize_job_record(job: dict) -> dict:
    """
    Enforces one identical 24-key schema and uniform YYYY-MM-DD date format
    on every job record (active or expired, old or new, across all platforms).
    """
    url = str(job.get("url") or "")
    platform = str(job.get("platform") or infer_platform(url))
    jid = str(job.get("job_id") or "")
    if platform == "wuzzuf" and jid and not jid.startswith("wu-"):
        jid = f"wu-{jid}"

    # Convert legacy Wuzzuf `application` dict if present
    if "apply_on_platform" in job:
        apply_on_platform = bool(job.get("apply_on_platform"))
        company_apply_url = job.get("company_apply_url")
    elif isinstance(job.get("application"), dict):
        app = job["application"]
        redirect_url = app.get("redirect_url")
        if app.get("type", "internal") == "internal" or not redirect_url:
            apply_on_platform, company_apply_url = True, None
        else:
            apply_on_platform, company_apply_url = False, str(redirect_url)
    else:
        apply_on_platform, company_apply_url = True, None

    exp = job.get("years_of_experience") or {}
    sal = job.get("salary") or {}
    sal_min = clean_val(sal.get("min"))
    sal_max = clean_val(sal.get("max"))
    hide_sal = sal.get("hide_salary")
    if hide_sal is None:
        hide_sal = (sal_min is None and sal_max is None)

    date_posted = normalize_iso_date_str(str(job.get("date_posted") or ""))
    last_seen = normalize_iso_date_str(str(job.get("last_seen_at") or "")) or date_posted or today_iso()

    return {
        "job_id": jid,
        "platform": platform,
        "url": url,
        "title": str(job.get("title") or "Unknown Title"),
        "company": str(job.get("company") or "Unknown Company"),
        "location": str(job.get("location") or LOCATION),
        "country": str(job.get("country") or COUNTRY_CODE),
        "workplace": str(job.get("workplace") or "On-site"),
        "seniority_level": str(job.get("seniority_level") or "Experienced"),
        "is_tech_job": bool(job.get("is_tech_job", True)),
        "platform_tags": [str(t).strip() for t in (job.get("platform_tags") or []) if str(t).strip()],
        "skills_and_tools": list(job.get("skills_and_tools") or []),
        "matched_tracks": list(job.get("matched_tracks") or []),
        "matched_skill_tracks": list(job.get("matched_skill_tracks") or []),
        "roadmap_skill_links": list(job.get("roadmap_skill_links") or []),
        "skills_source": str(job.get("skills_source") or "legacy_regex"),
        "years_of_experience": {
            "min": exp.get("min"),
            "max": exp.get("max"),
        },
        "education_level": str(job.get("education_level") or "Unspecified"),
        "salary": {
            "hide_salary": bool(hide_sal),
            "min": sal_min,
            "max": sal_max,
            "currency": clean_val(sal.get("currency")),
            "period": clean_val(sal.get("period")),
        },
        "apply_on_platform": apply_on_platform,
        "company_apply_url": str(company_apply_url) if company_apply_url else None,
        "date_posted": date_posted,
        "last_seen_at": last_seen,
        "is_active": bool(job.get("is_active", True)),
        "details": str(job.get("details") or ""),
    }


def apply_smart_expiry(
    existing_jobs: dict,
    live_wuzzuf_ids: set[str] | None = None,
    expiry_days: int = JOB_EXPIRY_DAYS,
) -> dict:
    """
    Fast, accurate job expiry with zero extra HTTP requests:
      - Wuzzuf: after a full crawl (`live_wuzzuf_ids` is not None), every saved Wuzzuf
        job not in today's live list is marked `is_active = False`; live ones stay True.
      - Indeed / Glassdoor / Bayt / LinkedIn (and Wuzzuf when not crawled this run):
        jobs whose `date_posted` (or `last_seen_at` fallback) is older than `expiry_days`
        are marked `is_active = False`.
    """
    today = date.today()
    today_str = today.isoformat()
    wuzzuf_expired = 0
    age_expired = 0

    for jid, job in existing_jobs.items():
        platform = job.get("platform") or infer_platform(job.get("url", ""))
        job["platform"] = platform

        if not job.get("last_seen_at"):
            posted = parse_iso_date(job.get("date_posted"))
            job["last_seen_at"] = posted.isoformat() if posted else today_str

        if platform == "wuzzuf" and live_wuzzuf_ids is not None:
            if jid in live_wuzzuf_ids:
                job["is_active"] = True
                job["last_seen_at"] = today_str
            else:
                if job.get("is_active", True):
                    wuzzuf_expired += 1
                job["is_active"] = False
            continue

        posted = parse_iso_date(job.get("date_posted"))
        seen = parse_iso_date(job.get("last_seen_at"))
        ref_date = posted or seen

        if ref_date is not None and (today - ref_date).days > expiry_days:
            if job.get("is_active", True):
                age_expired += 1
            job["is_active"] = False
        else:
            job.setdefault("is_active", True)

    return {"wuzzuf_expired": wuzzuf_expired, "age_expired": age_expired}


def infer_platform(url: str) -> str:
    u = (url or "").lower()
    for domain, name in (
        ("wuzzuf.net", "wuzzuf"),
        ("indeed.com", "indeed"),
        ("linkedin.com", "linkedin"),
        ("glassdoor.", "glassdoor"),
        ("bayt.com", "bayt"),
        ("google.com", "google"),
    ):
        if domain in u:
            return name
    return "unknown"


def get_wuzzuf_id(url: str, url_registry: dict) -> str:
    if url in url_registry:
        existing_id = str(url_registry[url])
        return existing_id if existing_id.startswith("wu-") else f"wu-{existing_id}"
    match = re.search(r"/jobs/p/([a-zA-Z0-9]+)", url)
    raw_id = match.group(1) if match else hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
    return raw_id if raw_id.startswith("wu-") else f"wu-{raw_id}"


def check_link_live(url: str, platform: str) -> bool:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    expired_phrases = {
        "wuzzuf": ('"status":"closed"', '"status":"expired"', "this job has expired"),
        "indeed": ("job has expired", "job is closed"),
        "linkedin": ("no longer accepting applications", "job is closed"),
        "glassdoor": ("this job has expired", "job is no longer available"),
        "bayt": ("this job is no longer available", "job has expired"),
    }
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status >= 400:
                return False
            # Wuzzuf redirects expired job links away from /jobs/p/
            if platform == "wuzzuf" and "/jobs/p/" not in resp.geturl():
                return False
            html = resp.read().decode("utf-8", errors="ignore").lower()
            if any(phrase in html for phrase in expired_phrases.get(platform, ())):
                return False
            return True
    except urllib.error.HTTPError as e:
        return e.code not in (404, 410)
    except Exception:
        # Don't falsely mark a job dead if the site just timed out or rate-limited us
        return True


def verify_and_clean_links(existing_jobs: dict, all_links: list) -> list:
    print("\n--- Checking active links ---")
    active_links = []
    purged = 0

    try:
        for idx, item in enumerate(all_links, start=1):
            job_id = item.get("job_id", "")
            platform = item.get("platform", "unknown")
            # Skip jobs already known to be expired so we don't waste requests
            if job_id in existing_jobs and existing_jobs[job_id].get("is_active") is False:
                purged += 1
                continue
            print(f"[{idx}/{len(all_links)}] {platform} ({job_id})...", end=" ", flush=True)

            if check_link_live(item.get("url", ""), platform):
                print("ACTIVE")
                active_links.append(item)
                if job_id in existing_jobs:
                    existing_jobs[job_id]["is_active"] = True
            else:
                # Keep the old job in jobs_data.json for analysis, just drop it from job_links.json
                print("EXPIRED")
                purged += 1
                if job_id in existing_jobs:
                    existing_jobs[job_id]["is_active"] = False

            time.sleep(0.3)
    except KeyboardInterrupt:
        # Keep every unchecked non-expired link active so nothing is lost on Ctrl+C
        checked_ids = {x.get("job_id") for x in active_links}
        for item in all_links:
            jid = item.get("job_id", "")
            if jid in checked_ids:
                continue
            if jid in existing_jobs and existing_jobs[jid].get("is_active") is False:
                continue
            active_links.append(item)
            if jid in existing_jobs:
                existing_jobs[jid].setdefault("is_active", True)
        print("\nLink check interrupted — keeping remaining unchecked links as ACTIVE and saving...")

    print(f"Link check done: {len(active_links)} active, {purged} expired.")
    return active_links


def parse_wuzzuf_page(page, job_url: str, job_id: str, location_default: str) -> dict:
    page.goto(job_url, wait_until="domcontentloaded", timeout=25000)
    html = page.content()

    # Grab structured SEO JSON-LD first if Wuzzuf included it
    job_posting = None
    for block in re.findall(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, re.DOTALL):
        try:
            data = json.loads(block)
            if isinstance(data, dict) and data.get("@type") == "JobPosting":
                job_posting = data
                break
        except Exception:
            pass

    # Wuzzuf also embeds the full React state JSON inside a script line
    job_attr = {}
    for line in html.split("\n"):
        if '"entities"' in line and '"job"' in line and '"collection"' in line:
            start, end = line.find("{"), line.rfind("}")
            if start != -1 and end != -1:
                try:
                    state = json.loads(line[start : end + 1])
                    jobs_col = state.get("entities", {}).get("job", {}).get("collection", {})
                    for obj in jobs_col.values():
                        attrs = obj.get("attributes", {})
                        slug = attrs.get("slug") or ""
                        uri = attrs.get("uri") or ""
                        if (slug and slug in job_url) or (uri and uri in job_url):
                            job_attr = attrs
                            break
                    if not job_attr and jobs_col:
                        main_ids = list(state.get("jobPage", {}).get("similarJobs", {}).keys())
                        if main_ids and main_ids[0] in jobs_col:
                            job_attr = jobs_col[main_ids[0]].get("attributes", {})
                except Exception:
                    pass

    title = job_attr.get("title") or (job_posting.get("title") if job_posting else "")
    if not title:
        h1 = page.locator("h1").first
        title = h1.inner_text() if h1.count() > 0 else "Unknown Title"

    company = job_posting.get("hiringOrganization", {}).get("name", "").strip() if job_posting else ""
    location = job_posting.get("jobLocation", {}).get("address", {}).get("addressRegion", "") if job_posting else ""
    date_posted = job_posting.get("datePosted", "") if job_posting else job_attr.get("postedAt", "")

    if job_posting:
        description = clean_html(job_posting.get("description", ""))
    elif "description" in job_attr:
        description = clean_html(f"{job_attr.get('description', '')}\n{job_attr.get('requirements', '')}")
    else:
        description = ""

    workplace = (job_attr.get("workplaceArrangement") or {}).get("displayedName")
    if not workplace:
        wp_match = re.search(r"/a/(On-Site|Hybrid|Remote)-Jobs", html)
        workplace = wp_match.group(1).replace("-", " ") if wp_match else "On-site"

    redirect_url = job_attr.get("redirectUrl")
    if job_attr.get("applicationType", "internal") == "internal" or not redirect_url:
        apply_on_platform, company_apply_url = True, None
    else:
        apply_on_platform, company_apply_url = False, redirect_url

    board_skills = [k.get("name") for k in job_attr.get("keywords", []) if isinstance(k, dict) and k.get("name")]
    intel = extract_job_intelligence(
        title=title,
        description=description,
        extra_skills=board_skills,
        use_llm=_LLM_ACTIVE,
        model=OLLAMA_MODEL,
    )
    skills = intel["skills_and_tools"]

    exp_data = job_attr.get("workExperienceYears") or {}
    exp_years = {"min": exp_data.get("min"), "max": exp_data.get("max")}
    if exp_years["min"] is None:
        exp_years = extract_experience(description)

    edu_data = (job_attr.get("candidatePreferences") or {}).get("educationLevel", {}).get("name")
    education = edu_data or extract_education(description)
    seniority = extract_seniority(title, (job_attr.get("careerLevel") or {}).get("name", ""))

    sal = job_attr.get("salary") or {}
    curr = sal.get("currency")
    period = sal.get("period")

    return {
        "job_id": job_id,
        "platform": "wuzzuf",
        "url": job_url,
        "title": title,
        "company": company or "Unknown Company",
        "location": location or location_default,
        "country": COUNTRY_CODE,
        "workplace": workplace,
        "seniority_level": seniority,
        "is_tech_job": intel["is_tech_job"],
        "platform_tags": board_skills,
        "skills_and_tools": skills,
        "matched_tracks": intel["matched_tracks"],
        "matched_skill_tracks": intel["matched_skill_tracks"],
        "roadmap_skill_links": intel["roadmap_skill_links"],
        "skills_source": intel["skills_source"],
        "years_of_experience": exp_years,
        "education_level": education,
        "salary": {
            "hide_salary": job_attr.get("hideSalary", True),
            "min": sal.get("min"),
            "max": sal.get("max"),
            "currency": curr.get("code") if isinstance(curr, dict) else curr,
            "period": period.get("name") if isinstance(period, dict) else period,
        },
        "apply_on_platform": apply_on_platform,
        "company_apply_url": company_apply_url,
        "date_posted": normalize_iso_date_str(str(date_posted or "")),
        "last_seen_at": today_iso(),
        "is_active": True,
        "details": description,
    }


def scrape_wuzzuf(existing_jobs: dict, url_registry: dict, location: str = LOCATION, max_pages=None, headless=False) -> tuple[list, set[str] | None]:
    from playwright.sync_api import sync_playwright

    print("\n--- Starting Wuzzuf ---")
    chromium_path = shutil.which("chromium") or shutil.which("google-chrome")
    collected = []
    links = []
    live_ids: set[str] = set()
    today_str = today_iso()

    with sync_playwright() as p:
        launch_args = {"headless": headless}
        if chromium_path:
            launch_args["executable_path"] = chromium_path
        browser = p.chromium.launch(**launch_args)
        page = browser.new_page()

        page_num = 0
        while True:
            if max_pages and page_num >= max_pages:
                break
            url = (
                "https://wuzzuf.net/a/IT-Software-Development-Jobs-in-Egypt"
                f"?start={page_num}&filters%5Broles%5D%5B0%5D=IT%2FSoftware%20Development&ref=browse-jobs"
            )
            page.goto(url, wait_until="domcontentloaded")

            # Wait briefly and check twice in case client-side cards are still hydrating
            first_try = page.locator("a.css-o171kl").evaluate_all(
                'els => els.map(e => e.href).filter(h => h.includes("/jobs/p/"))'
            )
            time.sleep(1.5)
            second_try = page.locator("a.css-o171kl").evaluate_all(
                'els => els.map(e => e.href).filter(h => h.includes("/jobs/p/"))'
            )
            page_links = list(dict.fromkeys(first_try + second_try))
            if not page_links:
                break

            links.extend(page_links)
            page_num += 1

        links = list(dict.fromkeys(links))
        print(f"Found {len(links)} Wuzzuf links.")

        for idx, job_url in enumerate(links, start=1):
            job_id = get_wuzzuf_id(job_url, url_registry)
            url_registry[job_url] = job_id
            live_ids.add(job_id)
            if job_id in existing_jobs:
                existing_jobs[job_id]["last_seen_at"] = today_str
                existing_jobs[job_id]["is_active"] = True
                continue

            print(f"[{idx}/{len(links)}] Wuzzuf: {job_id}")
            try:
                record = parse_wuzzuf_page(page, job_url, job_id, location)
                collected.append(record)
                existing_jobs[job_id] = record
                time.sleep(1)
            except Exception as e:
                print(f"  [!] Failed {job_url}: {e}")

        browser.close()

    print(f"Wuzzuf done: {len(collected)} new jobs ({len(live_ids)} currently live).")
    # Only return live_ids for expiry reconciliation if this was a full, non-empty crawl
    full_live_set = live_ids if (max_pages is None and len(live_ids) > 0) else None
    return collected, full_live_set


def build_jobspy_record(row, existing_jobs: dict, location_default: str) -> dict | None:
    job_url = str(clean_val(row.get("job_url")) or "")
    job_id = str(clean_val(row.get("id")) or "")
    if not job_id and job_url:
        job_id = hashlib.sha256(job_url.encode("utf-8")).hexdigest()[:12]
    if not job_id:
        return None
    if job_id in existing_jobs:
        existing_jobs[job_id]["last_seen_at"] = today_iso()
        return None

    title = str(clean_val(row.get("title")) or "Unknown Title")
    desc = str(clean_val(row.get("description")) or "")
    platform = str(clean_val(row.get("site")) or infer_platform(job_url))

    direct_url = clean_val(row.get("job_url_direct"))
    apply_on_platform = direct_url is None
    company_apply_url = str(direct_url) if direct_url else None

    wfh = str(clean_val(row.get("work_from_home_type")) or "").lower()
    if bool(clean_val(row.get("is_remote"))) or "remote" in wfh:
        workplace = "Remote"
    elif "hybrid" in wfh or "hybrid" in f"{title} {desc[:300]}".lower():
        workplace = "Hybrid"
    else:
        workplace = "On-site"

    exp_years = extract_experience(desc)
    if exp_years["min"] is None:
        exp_years = extract_experience(str(clean_val(row.get("experience_range")) or ""))

    sal_min = clean_val(row.get("min_amount"))
    sal_max = clean_val(row.get("max_amount"))

    raw_platform_skills = clean_val(row.get("skills"))
    if isinstance(raw_platform_skills, list):
        platform_tags = [str(s).strip() for s in raw_platform_skills if s]
    elif isinstance(raw_platform_skills, str) and raw_platform_skills.strip():
        platform_tags = [s.strip() for s in raw_platform_skills.split(",") if s.strip()]
    else:
        platform_tags = []

    intel = extract_job_intelligence(
        title=title,
        description=desc,
        extra_skills=platform_tags,
        use_llm=_LLM_ACTIVE,
        model=OLLAMA_MODEL,
    )

    return {
        "job_id": job_id,
        "platform": platform,
        "url": job_url,
        "title": title,
        "company": str(clean_val(row.get("company")) or "Unknown Company"),
        "location": str(clean_val(row.get("location")) or location_default),
        "country": COUNTRY_CODE,
        "workplace": workplace,
        "seniority_level": extract_seniority(title, clean_val(row.get("job_level"))),
        "is_tech_job": intel["is_tech_job"],
        "platform_tags": platform_tags,
        "skills_and_tools": intel["skills_and_tools"],
        "matched_tracks": intel["matched_tracks"],
        "matched_skill_tracks": intel["matched_skill_tracks"],
        "roadmap_skill_links": intel["roadmap_skill_links"],
        "skills_source": intel["skills_source"],
        "years_of_experience": exp_years,
        "education_level": extract_education(desc),
        "salary": {
            "hide_salary": (sal_min is None and sal_max is None),
            "min": sal_min,
            "max": sal_max,
            "currency": clean_val(row.get("currency")),
            "period": clean_val(row.get("interval")),
        },
        "apply_on_platform": apply_on_platform,
        "company_apply_url": company_apply_url,
        "date_posted": normalize_iso_date_str(str(clean_val(row.get("date_posted")) or "")),
        "last_seen_at": today_iso(),
        "is_active": True,
        "details": desc,
    }


def load_state(state_file: Path) -> dict:
    if state_file.exists():
        try:
            return json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_state(state_file: Path, state: dict):
    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


_LINKEDIN_PATCHED = False


def patch_linkedin_delay(min_delay: float = 2.5, max_delay: float = 4.5):
    """Adds a randomized pause before each LinkedIn detail fetch to prevent 429 bans."""
    global _LINKEDIN_PATCHED
    if _LINKEDIN_PATCHED:
        return
    from jobspy.linkedin import LinkedIn
    orig_fetch = LinkedIn._fetch_details

    def slow_fetch(self, job_id: str):
        time.sleep(random.uniform(min_delay, max_delay))
        return orig_fetch(self, job_id)

    LinkedIn._fetch_details = slow_fetch
    _LINKEDIN_PATCHED = True


def scrape_jobspy(
    platform: str,
    existing_jobs: dict,
    state: dict,
    state_file: Path,
    location: str,
    results_override=None,
    max_queries=None,
) -> list:
    from jobspy import scrape_jobs

    # Per-platform settings (queries, page size, whether we advance offset, delay)
    settings = {
        "indeed": (TECH_QUERIES, 25, True, 3),
        "linkedin": (BROAD_QUERIES, 10, False, 8),
        "google": (BROAD_QUERIES, 20, False, 4),
        "glassdoor": (TECH_QUERIES, 20, True, 3),
        "bayt": (TECH_QUERIES, 20, True, 3),
    }
    queries, default_results, use_offset, delay = settings[platform]
    if max_queries:
        queries = queries[:max_queries]
    results_wanted = results_override or default_results

    state_key = f"{platform}_offsets"
    offsets = state.get(state_key, {})
    collected = []

    print(f"\n--- Starting {platform.title()} ({len(queries)} queries) ---")
    for idx, query in enumerate(queries, start=1):
        offset = offsets.get(query, 0) if use_offset else 0
        print(f"[{idx}/{len(queries)}] {platform}: '{query}'" + (f" (offset={offset})" if use_offset else ""))

        kwargs = {
            "site_name": [platform],
            "search_term": query,
            "location": location,
            "results_wanted": results_wanted,
        }
        if use_offset:
            kwargs["offset"] = offset

        if platform == "indeed":
            kwargs["country_indeed"] = "egypt"
        elif platform == "glassdoor":
            # jobspy doesn't list Egypt in its Glassdoor domains, so we use glassdoor.com ('usa')
            # and let location='Egypt' filter the actual results
            kwargs["country_indeed"] = "usa"
            kwargs["fetch_description"] = True
        elif platform == "linkedin":
            patch_linkedin_delay(2.5, 4.5)
            kwargs["fetch_description"] = True
        elif platform == "bayt":
            kwargs["fetch_description"] = True
        elif platform == "google":
            kwargs["google_search_term"] = f"{query} jobs in {location}"

        try:
            df = scrape_jobs(**kwargs)
        except Exception as e:
            print(f"  -> skipped ({e})")
            time.sleep(delay)
            continue

        added = 0
        for _, row in df.iterrows():
            record = build_jobspy_record(row, existing_jobs, location)
            if record:
                collected.append(record)
                existing_jobs[record["job_id"]] = record
                added += 1

        if use_offset:
            # Wrap back to page 1 once we reach the end of available results for a query
            if len(df) < results_wanted:
                offsets[query] = 0
            else:
                offsets[query] = offset + results_wanted
            state[state_key] = offsets
            save_state(state_file, state)

        print(f"  -> {len(df)} fetched, {added} new")
        time.sleep(delay)

    print(f"{platform.title()} done: {len(collected)} new jobs.")
    return collected


def atomic_write_json(path: Path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def save_outputs(output_dir: Path, jobs_list: list, active_links: list, initial_count: int):
    normalized_jobs = [normalize_job_record(j) for j in jobs_list]
    normalized_links = [
        {"job_id": str(x.get("job_id") or ""), "platform": str(x.get("platform") or ""), "url": str(x.get("url") or "")}
        for x in active_links
    ]
    atomic_write_json(output_dir / "jobs_data.json", normalized_jobs)
    atomic_write_json(output_dir / "job_links.json", normalized_links)

    try:
        import pandas as pd

        rows = []
        for j in normalized_jobs:
            exp = j["years_of_experience"]
            sal = j["salary"]
            rows.append({
                "Job ID": j["job_id"],
                "Platform": j["platform"],
                "Title": j["title"],
                "Company": j["company"],
                "Location": j["location"],
                "Country": j["country"],
                "Workplace": j["workplace"],
                "Seniority": j["seniority_level"],
                "Min Exp (Years)": exp["min"],
                "Max Exp (Years)": exp["max"],
                "Education": j["education_level"],
                "Is Tech Job": j["is_tech_job"],
                "Matched Tracks": ", ".join(j["matched_tracks"]),
                "Matched Skill Tracks": ", ".join(j["matched_skill_tracks"]),
                "Skills": ", ".join(j["skills_and_tools"]),
                "Skills Source": j["skills_source"],
                "Salary Min": sal["min"],
                "Salary Max": sal["max"],
                "Salary Currency": sal["currency"],
                "Apply On Platform": j["apply_on_platform"],
                "Company Apply URL": j["company_apply_url"],
                "Date Posted": j["date_posted"],
                "Last Seen": j["last_seen_at"],
                "Is Active": j["is_active"],
                "URL": j["url"],
            })
        pd.DataFrame(rows).to_csv(output_dir / "jobs_data.csv", index=False)
    except Exception as e:
        print(f"CSV export skipped ({e})")

    active_count = sum(1 for j in normalized_jobs if j["is_active"])
    print(
        f"\nDONE: +{len(normalized_jobs) - initial_count} new jobs | "
        f"{len(normalized_jobs)} total ({active_count} active, {len(normalized_jobs) - active_count} expired)"
    )


def main():
    global _LLM_ACTIVE, OLLAMA_MODEL
    parser = argparse.ArgumentParser(description="Scrape Egypt tech jobs across 6 platforms.")
    parser.add_argument("--platforms", nargs="+", choices=ALL_PLATFORMS, default=None)
    parser.add_argument("--location", default=LOCATION)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--max-wuzzuf-pages", type=int, default=None)
    parser.add_argument("--results-per-query", type=int, default=None)
    parser.add_argument("--max-queries", type=int, default=None)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--verify", action="store_true", help="Force slow HTTP active-link verification on")
    parser.add_argument("--no-verify", action="store_true", help="Force HTTP active-link verification off")
    parser.add_argument("--expiry-days", type=int, default=JOB_EXPIRY_DAYS, help=f"Auto-expire jobs older than N days (default: {JOB_EXPIRY_DAYS})")
    parser.add_argument("--no-llm", action="store_true", help="Disable Ollama LLM extraction and use fixed regex")
    parser.add_argument("--model", default=OLLAMA_MODEL, help=f"Ollama model (default: {OLLAMA_MODEL})")
    args = parser.parse_args()

    OLLAMA_MODEL = args.model
    catalog = get_roadmap_catalog()
    print(f"Roadmap v3 catalog: {len(catalog.role_tracks)} role tracks, {len(catalog.skill_tracks)} skill tracks.")
    if USE_LLM_EXTRACTION and not args.no_llm:
        ok, msg = check_ollama_available(model=OLLAMA_MODEL)
        _LLM_ACTIVE = ok
        print(f"Skill Extraction: {'LLM (' + OLLAMA_MODEL + ')' if ok else 'Regex fallback (' + msg + ')'}")
    else:
        _LLM_ACTIVE = False
        print("Skill Extraction: Fixed Regex fallback")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    jobs_file = args.output_dir / "jobs_data.json"
    state_file = args.output_dir / "scraper_state.json"

    existing_jobs = {}
    url_registry = {}
    if jobs_file.exists():
        try:
            for job in json.loads(jobs_file.read_text(encoding="utf-8")):
                if isinstance(job, dict) and "job_id" in job:
                    job.setdefault("platform", infer_platform(job.get("url", "")))
                    existing_jobs[job["job_id"]] = job
                    if "url" in job:
                        url_registry[job["url"]] = job["job_id"]
            print(f"Loaded {len(existing_jobs)} existing jobs.")
        except Exception as e:
            print(f"Starting fresh database ({e}).")

    enabled_map = {
        "wuzzuf": ENABLE_WUZZUF,
        "indeed": ENABLE_INDEED,
        "linkedin": ENABLE_LINKEDIN,
        "google": ENABLE_GOOGLE,
        "glassdoor": ENABLE_GLASSDOOR,
        "bayt": ENABLE_BAYT,
    }
    platforms = args.platforms if args.platforms is not None else [p for p, on in enabled_map.items() if on]

    initial_count = len(existing_jobs)
    state = load_state(state_file)
    live_wuzzuf_ids = None

    try:
        if "wuzzuf" in platforms:
            _, live_wuzzuf_ids = scrape_wuzzuf(existing_jobs, url_registry, args.location, args.max_wuzzuf_pages, args.headless)
            atomic_write_json(jobs_file, list(existing_jobs.values()))

        for platform in ("indeed", "linkedin", "google", "glassdoor", "bayt"):
            if platform in platforms:
                scrape_jobspy(
                    platform,
                    existing_jobs,
                    state,
                    state_file,
                    args.location,
                    args.results_per_query,
                    args.max_queries,
                )
                atomic_write_json(jobs_file, list(existing_jobs.values()))
    except KeyboardInterrupt:
        print("\nInterrupted by user — saving progress collected so far...")

    # Fast, zero-extra-request smart expiry (Wuzzuf live list + age-based expiry)
    exp_stats = apply_smart_expiry(existing_jobs, live_wuzzuf_ids=live_wuzzuf_ids, expiry_days=args.expiry_days)
    print(
        f"Smart expiry (>{args.expiry_days}d / Wuzzuf live list): "
        f"{exp_stats['wuzzuf_expired']} Wuzzuf expired, {exp_stats['age_expired']} age-expired."
    )

    all_links = [
        {"job_id": j["job_id"], "platform": j["platform"], "url": j["url"]}
        for j in existing_jobs.values()
        if j.get("url")
    ]
    do_verify = (VERIFY_ACTIVE_LINKS or args.verify) and not args.no_verify
    if do_verify and all_links:
        active_links = verify_and_clean_links(existing_jobs, all_links)
    else:
        active_links = [
            link for link in all_links
            if existing_jobs.get(link["job_id"], {}).get("is_active", True)
        ]

    save_outputs(args.output_dir, list(existing_jobs.values()), active_links, initial_count)


if __name__ == "__main__":
    main()
