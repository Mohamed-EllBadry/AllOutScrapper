#!/usr/bin/env python3
"""
Resumable Local LLM Job Enricher for AllOutScrapper (data/jobs_data.json)
=========================================================================
Backfills existing jobs in data/jobs_data.json using local Ollama (qwen3.5:4b),
bridges them to the CareerGap v3 ordered roadmap catalog, and optionally cleans
old seniority/experience bugs (like 'International'->Internship or 130-yr exp).

Examples:
  # Preview on 8 diverse real jobs (C++, C#, .NET, 0-skill, Glassdoor/Bayt, non-tech) without saving:
  python3 enrich_jobs_llm.py --sample-test

  # Enrich the 550 zero-skill jobs first (saves every 20 jobs, Ctrl+C safe):
  python3 enrich_jobs_llm.py --only-zero-skills

  # Enrich all 3,133 jobs (also fixes bad seniority & >20yr experience values):
  python3 enrich_jobs_llm.py --fix-metadata
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

from all_out_scraper import atomic_write_json, extract_experience, extract_seniority, normalize_job_record
from llm_skill_extractor import (
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_URL,
    check_ollama_available,
    deduplicate_skills,
    extract_job_intelligence,
    extract_safe_regex_skills,
    get_roadmap_catalog,
)

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
JOBS_JSON_FILE = DATA_DIR / "jobs_data.json"
JOBS_CSV_FILE = DATA_DIR / "jobs_data.csv"


def export_csv(jobs: list[dict], csv_path: Path, quiet: bool = False) -> None:
    try:
        import pandas as pd
    except ImportError:
        if not quiet:
            print("Notice: pandas not installed; skipped CSV export.")
        return

    rows = []
    for j in jobs:
        exp = j.get("years_of_experience") or {}
        sal = j.get("salary") or {}
        rows.append({
            "Job ID": j.get("job_id", ""),
            "Platform": j.get("platform", ""),
            "Title": j.get("title", ""),
            "Company": j.get("company", ""),
            "Location": j.get("location", ""),
            "Country": j.get("country", ""),
            "Workplace": j.get("workplace", ""),
            "Seniority": j.get("seniority_level", ""),
            "Min Exp (Years)": exp.get("min"),
            "Max Exp (Years)": exp.get("max"),
            "Education": j.get("education_level", ""),
            "Is Tech Job": j.get("is_tech_job", True),
            "Matched Tracks": ", ".join(j.get("matched_tracks") or []),
            "Matched Skill Tracks": ", ".join(j.get("matched_skill_tracks") or []),
            "Skills": ", ".join(j.get("skills_and_tools") or []),
            "Skills Source": j.get("skills_source", ""),
            "Salary Min": sal.get("min"),
            "Salary Max": sal.get("max"),
            "Salary Currency": sal.get("currency"),
            "Apply On Platform": j.get("apply_on_platform"),
            "Company Apply URL": j.get("company_apply_url"),
            "Date Posted": j.get("date_posted", ""),
            "Last Seen": j.get("last_seen_at", ""),
            "Is Active": j.get("is_active", True),
            "URL": j.get("url", ""),
        })
    tmp_csv = csv_path.with_suffix(csv_path.suffix + ".tmp")
    pd.DataFrame(rows).to_csv(tmp_csv, index=False)
    tmp_csv.replace(csv_path)
    if not quiet:
        print(f"[Saved] Exported updated CSV: {csv_path}")


def pick_diverse_sample(jobs: list[dict]) -> list[int]:
    """Selects 8 diverse jobs across platforms covering all bugs & edge cases."""
    picked: list[int] = []
    used: set[int] = set()

    def add_first(predicate):
        for i, j in enumerate(jobs):
            if i not in used and predicate(j):
                picked.append(i)
                used.add(i)
                return

    # 1) C++ missed by old \b regex
    add_first(lambda j: "C++" not in (j.get("skills_and_tools") or []) and re.search(r"(?<![A-Za-z0-9_])C\+\+(?![A-Za-z0-9_])", j.get("details") or "", re.I))
    # 2) C# missed by old \b regex
    add_first(lambda j: "C#" not in (j.get("skills_and_tools") or []) and re.search(r"(?<![A-Za-z0-9_])C#(?![A-Za-z0-9_])", j.get("details") or "", re.I))
    # 3) .NET missed by old \b regex
    add_first(lambda j: ".NET" not in (j.get("skills_and_tools") or []) and re.search(r"(?<![A-Za-z0-9_])\.NET(?![A-Za-z0-9_])", j.get("details") or "", re.I))
    # 4) 0-skill tech job (e.g. UI/UX or Flutter/Odoo)
    add_first(lambda j: not j.get("skills_and_tools") and any(k in (j.get("title") or "").lower() for k in ("ui/ux", "ux", "odoo", "flutter", "designer")) and len(j.get("details") or "") > 150)
    # 5) Glassdoor job
    add_first(lambda j: j.get("platform") == "glassdoor" and len(j.get("details") or "") > 200)
    # 6) Bayt job
    add_first(lambda j: j.get("platform") == "bayt" and len(j.get("details") or "") > 200)
    # 7) Buggy seniority/experience job ('International'->Internship or >20 yr exp)
    add_first(lambda j: ((j.get("years_of_experience") or {}).get("min") or 0) > 20)
    # 8) False Internship ('International') or non-tech job
    add_first(lambda j: "international" in (j.get("title") or "").lower() or "tenant" in (j.get("title") or "").lower())

    return picked


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Enrich AllOutScrapper data/jobs_data.json with local Ollama & v3 roadmap links."
    )
    parser.add_argument("--input", type=Path, default=JOBS_JSON_FILE, help="Path to jobs_data.json")
    parser.add_argument("--model", default=DEFAULT_OLLAMA_MODEL, help=f"Ollama model (default: {DEFAULT_OLLAMA_MODEL})")
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL, help="Ollama /api/chat endpoint")
    parser.add_argument("--limit", type=int, default=None, help="Max number of jobs to process")
    parser.add_argument("--save-every", type=int, default=20, help="Checkpoint interval (default: 20)")
    parser.add_argument("--only-zero-skills", action="store_true", help="Only process jobs with 0 skills")
    parser.add_argument("--fix-metadata", action="store_true", help="Also re-run fixed seniority & experience parsers")
    parser.add_argument("--force", action="store_true", help="Re-process even already-enriched jobs")
    parser.add_argument("--include-nontech", action="store_true", help="Also process jobs already marked is_tech_job=False (skipped by default)")
    parser.add_argument("--sync-regex-union", action="store_true", help="Offline fast pass: union safe regex skills + platform_tags into tech jobs and re-link roadmaps (no Ollama calls)")
    parser.add_argument("--no-llm", action="store_true", help="Use fixed regex + v3 bridge only (no Ollama)")
    parser.add_argument("--dry-run", action="store_true", help="Print results without modifying files")
    parser.add_argument("--sample-test", action="store_true", help="Dry-run on 8 diverse real jobs across platforms")
    args = parser.parse_args()

    if not args.input.exists():
        sys.exit(f"Error: {args.input} not found.")

    use_llm = not args.no_llm
    dry_run = args.dry_run or args.sample_test
    fix_meta = args.fix_metadata or args.sample_test
    target_source = f"llm:{args.model}" if use_llm else "regex_fallback"

    catalog = get_roadmap_catalog()
    print("=" * 68)
    print(f"AllOutScrapper Job Enricher | mode={'LLM (' + args.model + ')' if use_llm else 'Fixed Regex'}")
    print(f"v3 Roadmap Catalog: {len(catalog.role_tracks)} role tracks, {len(catalog.skill_tracks)} skill tracks")
    print("=" * 68)

    if args.sync_regex_union:
        jobs = json.loads(args.input.read_text(encoding="utf-8"))
        print(f"Loaded {len(jobs)} jobs from {args.input} [offline safe-regex union pass].")
        updated = 0
        added_total = 0
        for idx, job in enumerate(jobs):
            if job.get("is_tech_job") is False:
                continue
            title = job.get("title") or ""
            details = job.get("details") or ""
            old_skills = list(job.get("skills_and_tools") or [])
            saved_tags = list(job.get("platform_tags") or [])
            safe_skills = extract_safe_regex_skills(f"{title}\n{details}")
            merged = deduplicate_skills(old_skills + safe_skills + saved_tags)
            if merged != old_skills:
                updated += 1
                added_total += max(0, len(merged) - len(old_skills))
                if not dry_run:
                    bridge = catalog.link_job(merged, list(job.get("matched_tracks") or []))
                    job["skills_and_tools"] = merged
                    job["matched_tracks"] = bridge["matched_tracks"]
                    job["matched_skill_tracks"] = bridge["matched_skill_tracks"]
                    job["roadmap_skill_links"] = bridge["roadmap_skill_links"]
                    jobs[idx] = normalize_job_record(job)
        if not dry_run and updated > 0:
            atomic_write_json(args.input, jobs)
            print(f"[Saved] Updated {updated} tech job(s) (+{added_total} skill hits) in {args.input}.")
            if args.input.resolve() == JOBS_JSON_FILE.resolve():
                export_csv(jobs, JOBS_CSV_FILE)
        else:
            print(f"[{'DRY RUN' if dry_run else 'Done'}] {updated} tech job(s) would gain +{added_total} skill hits.")
        return

    if use_llm:
        ok, msg = check_ollama_available(ollama_url=args.ollama_url, model=args.model)
        if not ok:
            sys.exit(f"Error: {msg}\nStart Ollama (`ollama serve`) or pass --no-llm.")
        print(f"✓ {msg}")

    jobs = json.loads(args.input.read_text(encoding="utf-8"))
    print(f"Loaded {len(jobs)} jobs from {args.input}.")

    if args.sample_test:
        target_indices = pick_diverse_sample(jobs)
    else:
        skipped_nontech = 0
        target_indices = []
        for idx, job in enumerate(jobs):
            if not args.include_nontech and job.get("is_tech_job") is False:
                skipped_nontech += 1
                continue
            if not args.force and job.get("skills_source") == target_source:
                continue
            if args.only_zero_skills and job.get("skills_and_tools"):
                continue
            target_indices.append(idx)
        if skipped_nontech:
            print(f"Skipping {skipped_nontech} non-tech job(s) (pass --include-nontech to re-check them).")
        if args.limit is not None:
            target_indices = target_indices[:args.limit]

    if not target_indices:
        print("Nothing left to enrich — all matching jobs are already up to date!")
        return

    print(f"Processing {len(target_indices)} job(s){' [DRY RUN — no files modified]' if dry_run else ''}...\n")

    processed = 0
    tech_count = 0
    nontech_count = 0
    start_time = time.time()

    try:
        for step, idx in enumerate(target_indices, start=1):
            job = jobs[idx]
            title = job.get("title") or ""
            details = job.get("details") or ""
            old_skills = job.get("skills_and_tools") or []
            old_exp = job.get("years_of_experience")
            old_sen = job.get("seniority_level")
            saved_tags = job.get("platform_tags") or []
            extra = saved_tags if saved_tags else (old_skills if not details.strip() else None)

            t0 = time.time()
            intel = extract_job_intelligence(
                title=title,
                description=details,
                extra_skills=extra,
                use_llm=use_llm,
                model=args.model,
                ollama_url=args.ollama_url,
                catalog=catalog,
            )
            dt = time.time() - t0

            if fix_meta and details.strip():
                old_min = (old_exp or {}).get("min")
                old_max = (old_exp or {}).get("max")
                exp_is_bad = (
                    (old_min is not None and old_min > 20)
                    or (old_max is not None and old_max > 25)
                    or old_min is None
                )
                new_exp = extract_experience(details) if exp_is_bad else old_exp
            else:
                new_exp = old_exp

            if fix_meta:
                # Preserve valid board-provided levels (e.g. Wuzzuf careerLevel),
                # while still correcting false substring 'Internship'/'Mid Level' matches.
                fallback_board = "" if old_sen in ("Internship", "Mid Level", "Experienced") else (old_sen or "")
                new_sen = extract_seniority(title, board_level=fallback_board)
            else:
                new_sen = old_sen

            if intel["is_tech_job"]:
                tech_count += 1
            else:
                nontech_count += 1

            status = "TECH" if intel["is_tech_job"] else "NON-TECH"
            print(f"[{step}/{len(target_indices)}] ({dt:.2f}s) [{status}] {job.get('platform')}:{job.get('job_id')} — {title}")
            if dry_run:
                print(f"    OLD skills ({len(old_skills)}): {old_skills}")
                print(f"    NEW skills ({len(intel['skills_and_tools'])}): {intel['skills_and_tools']}")
                print(f"    v3 tracks : roles={intel['matched_tracks']} | skill_tracks={intel['matched_skill_tracks']}")
                if fix_meta and (new_exp != old_exp or new_sen != old_sen):
                    print(f"    META FIX  : exp {old_exp} -> {new_exp} | seniority '{old_sen}' -> '{new_sen}'")
            else:
                print(f"    skills: {len(old_skills)} -> {len(intel['skills_and_tools'])} | tracks: {intel['matched_tracks']}")

            if not dry_run:
                job["is_tech_job"] = intel["is_tech_job"]
                job["skills_and_tools"] = intel["skills_and_tools"]
                job["matched_tracks"] = intel["matched_tracks"]
                job["matched_skill_tracks"] = intel["matched_skill_tracks"]
                job["roadmap_skill_links"] = intel["roadmap_skill_links"]
                job["skills_source"] = intel["skills_source"]
                if fix_meta:
                    if details.strip():
                        job["years_of_experience"] = new_exp
                    job["seniority_level"] = new_sen
                jobs[idx] = normalize_job_record(job)

            processed += 1
            if not dry_run and processed % args.save_every == 0:
                atomic_write_json(args.input, jobs)
                if args.input.resolve() == JOBS_JSON_FILE.resolve():
                    export_csv(jobs, JOBS_CSV_FILE, quiet=True)
                elapsed = time.time() - start_time
                rate = processed / max(elapsed, 0.001)
                remaining = (len(target_indices) - processed) / max(rate, 0.001)
                print(f"  [Checkpoint saved (JSON + CSV): {processed}/{len(target_indices)} | ~{remaining/60:.1f} min remaining]")

    except KeyboardInterrupt:
        print("\nInterrupted by user.")
        if not dry_run and processed > 0:
            atomic_write_json(args.input, jobs)
            if args.input.resolve() == JOBS_JSON_FILE.resolve():
                export_csv(jobs, JOBS_CSV_FILE)
            print(f"[Saved] Progress saved after {processed} jobs. Run again to resume!")
        return

    elapsed = time.time() - start_time
    if not dry_run:
        atomic_write_json(args.input, jobs)
        print(f"\n[Saved] Updated {args.input} ({processed} jobs enriched).")
        if args.input.resolve() == JOBS_JSON_FILE.resolve():
            export_csv(jobs, JOBS_CSV_FILE)

    print("\n" + "=" * 68)
    print(f"DONE: {processed} jobs processed in {elapsed:.1f}s ({elapsed/max(processed,1):.2f}s/job)")
    print(f"Tech jobs: {tech_count} | Non-tech filtered: {nontech_count}")
    print("=" * 68)


if __name__ == "__main__":
    main()
