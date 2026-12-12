# AllOutScrapper (Egypt Tech Jobs)

A unified Python job scraper and local-LLM skill extractor for **SIRIUS / CareerGap** that collects **tech-related job postings in Egypt** across **6 platforms**, extracts normalized technical skills with local Ollama (`qwen3.5:4b`), filters out non-tech noise, bridges every job to the CareerGap v3 ordered roadmaps, and tracks active links.

## Supported Platforms

| Platform | Backend | Pagination / Notes |
| --- | --- | --- |
| **Wuzzuf** | Playwright | Crawls IT & Software Development pages in Egypt |
| **Indeed** | `python-jobspy` | 47 tech queries with persistent offset pagination (auto-wraps to page 1 when exhausted) |
| **LinkedIn** | `python-jobspy` | 8 broad queries with randomized per-page detail delay (2.5–4.5s) to prevent `429` bans |
| **Glassdoor** | `python-jobspy` | 47 tech queries routed through `glassdoor.com` filtered to `Egypt` with offset pagination |
| **Bayt** | `python-jobspy` | 47 tech queries in `Egypt` with offset pagination |
| **Google Jobs** | `python-jobspy` | 8 broad queries (`<query> jobs in Egypt`); disabled by default |

## Folder Structure

```text
AllOutScrapper/
├── README.md
├── LICENSE
├── requirements.txt
├── .gitignore
├── scripts/
│   ├── all_out_scraper.py       # Main 6-platform job scraper
│   ├── llm_skill_extractor.py   # Local Ollama (qwen3.5:4b) extractor & v3 roadmap bridge
│   └── enrich_jobs_llm.py       # Resumable backfill & metadata fixer for existing jobs
└── data/                        # Generated outputs (gitignored)
    ├── jobs_data.json
    ├── jobs_data.csv
    ├── job_links.json
    └── scraper_state.json
```

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium

# Optional (recommended): local LLM skill extraction via Ollama
ollama pull qwen3.5:4b
```

## Usage

### 1. Scrape new jobs
```bash
# Run enabled platforms (uses local Ollama qwen3.5:4b if running, otherwise fixed regex)
python scripts/all_out_scraper.py

# Scrape specific platforms
python scripts/all_out_scraper.py --platforms wuzzuf indeed glassdoor bayt

# Quick test run without Ollama
python scripts/all_out_scraper.py --platforms glassdoor bayt --max-queries 2 --results-per-query 5 --no-llm --no-verify

# Force active-link verification on
python scripts/all_out_scraper.py --verify
```

### 2. Backfill existing `data/jobs_data.json` with local LLM
```bash
# Dry-run on 8 diverse real jobs (no files modified)
python3 scripts/enrich_jobs_llm.py --sample-test

# Enrich only jobs currently missing skills (saves every 20 jobs, Ctrl+C safe)
python3 scripts/enrich_jobs_llm.py --only-zero-skills --fix-metadata

# Enrich the entire dataset (resumable if interrupted)
python3 scripts/enrich_jobs_llm.py --fix-metadata
```

## Output Files (saved under `data/` by default)

- `data/jobs_data.json` — Cumulative database of all scraped jobs (active and expired), deduplicated by `job_id`.
- `data/job_links.json` — Currently active job URLs only (expired/closed postings are removed).
- `data/jobs_data.csv` — Flat spreadsheet export for Excel / pandas analysis.
- `data/scraper_state.json` — Persistent pagination offsets per query for Indeed, Glassdoor, and Bayt.

## Unified Job Record Schema

Each entry in `data/jobs_data.json` contains:
- `job_id`, `platform`, `url`, `is_active`, `is_tech_job`
- `title`, `company`, `location`, `country`, `workplace` (`On-site`, `Hybrid`, or `Remote`)
- `seniority_level`, `years_of_experience` (`min`, `max`), `education_level`
- `skills_and_tools`, `skills_source` (`llm:qwen3.5:4b` or `regex_fallback`)
- `matched_tracks` (v3 role track slugs), `matched_skill_tracks` (v3 skill track slugs), `roadmap_skill_links` (v3 `node_id` links)
- `salary` (`hide_salary`, `min`, `max`, `currency`, `period`)
- `apply_on_platform`, `company_apply_url`, `date_posted`, `details`
