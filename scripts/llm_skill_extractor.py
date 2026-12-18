#!/usr/bin/env python3
"""
Local LLM Skill Extractor & v3 Roadmap Bridge for AllOutScrapper / CareerGap
============================================================================
Replaces fragile hardcoded keyword regexes with a local Ollama model
(default: qwen3.5:4b) using structured JSON output, while also:
  1. Providing a fixed word-boundary regex fallback (handles C++, C#, .NET, etc.)
  2. Filtering out non-tech job noise (`is_tech_job`)
  3. Normalizing extracted skill names to canonical forms
  4. Bridging every job's tracks and skills to the CareerGap v3 ordered roadmap catalog
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

# Default Ollama settings (override with environment variables if desired)
DEFAULT_OLLAMA_URL = os.environ.get("CAREERGAP_OLLAMA_URL", "http://localhost:11434/api/chat")
DEFAULT_OLLAMA_MODEL = os.environ.get("CAREERGAP_OLLAMA_MODEL", "qwen3.5:4b")
DEFAULT_NUM_CTX = int(os.environ.get("CAREERGAP_OLLAMA_NUM_CTX", "8192"))
DEFAULT_MAX_DESC_CHARS = int(os.environ.get("CAREERGAP_OLLAMA_MAX_DESC_CHARS", "12000"))
DEFAULT_TIMEOUT_SECONDS = int(os.environ.get("CAREERGAP_OLLAMA_TIMEOUT", "60"))


def _resolve_default_roadmaps_file() -> Path:
    env_path = os.environ.get("CAREERGAP_ROADMAPS_FILE")
    if env_path:
        return Path(env_path).expanduser()
    project_root = Path(__file__).resolve().parent.parent
    candidates = [
        project_root.parent / "CareerGap" / "Code" / "Roadmaps" / "generated" / "ordered_roadmaps.json",
        project_root / "Roadmaps" / "generated" / "ordered_roadmaps.json",
        Path.home() / "Projects" / "CareerGap" / "Code" / "Roadmaps" / "generated" / "ordered_roadmaps.json",
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[0]


DEFAULT_V3_ROADMAPS_FILE = _resolve_default_roadmaps_file()

# Fallback tech keywords (used only when Ollama is unavailable or disabled)
FALLBACK_TECH_KEYWORDS = [
    "Python", "C++", "C#", "C", "Java", "JavaScript", "TypeScript", "Go", "Golang",
    "Rust", "PHP", "Ruby", "Swift", "Kotlin", "Scala", "Dart", "R", "MATLAB",

    "React", "React Native", "Angular", "Vue", "Node.js", "Django", "FastAPI",
    "Flask", "Spring Boot", ".NET", "ASP.NET", "ASP.NET Core", "Express", "Laravel",
    "Next.js", "NestJS", "Flutter", "Ionic", "Tailwind CSS", "Bootstrap", "jQuery",
    "Pandas", "NumPy", "PyTorch", "TensorFlow", "Scikit-learn", "Odoo",

    "SQL", "NoSQL", "PostgreSQL", "MySQL", "SQL Server", "MongoDB", "Redis", "Oracle",
    "SQLite", "Elasticsearch", "Cassandra", "DynamoDB", "Firebase", "Power BI", "Tableau",

    "AWS", "Azure", "GCP", "Docker", "Kubernetes", "Linux", "Git", "GitHub",
    "GitLab", "CI/CD", "Jenkins", "Terraform", "Ansible", "Nginx",

    "Figma", "Adobe XD", "Selenium", "Playwright", "Cypress", "Postman", "Jira",

    "OOP", "REST API", "GraphQL", "Microservices", "Data Structures", "Algorithms",
    "Machine Learning", "Deep Learning", "AI", "Agile", "Scrum", "DevOps",
]

# Canonical alias normalization (lowercase key -> canonical display name)
SKILL_ALIASES: dict[str, str] = {
    # Languages
    "js": "JavaScript",
    "javascript": "JavaScript",
    "es6": "JavaScript",
    "ecmascript": "JavaScript",
    "ts": "TypeScript",
    "typescript": "TypeScript",
    "py": "Python",
    "python": "Python",
    "python3": "Python",
    "python 3": "Python",
    "golang": "Go",
    "go": "Go",
    "go lang": "Go",
    "c sharp": "C#",
    "csharp": "C#",
    "c#": "C#",
    "c++": "C++",
    "cpp": "C++",
    "c/c++": "C++",
    "html5": "HTML",
    "html": "HTML",
    "css3": "CSS",
    "css": "CSS",
    "bash": "Bash",
    "shell": "Shell / Bash",
    "shell scripting": "Shell / Bash",
    "bash scripting": "Shell / Bash",

    # Frameworks & Libraries
    "react": "React",
    "react.js": "React",
    "reactjs": "React",
    "react native": "React Native",
    "vue": "Vue.js",
    "vue.js": "Vue.js",
    "vuejs": "Vue.js",
    "angular": "Angular",
    "angularjs": "Angular",
    "next": "Next.js",
    "next.js": "Next.js",
    "nextjs": "Next.js",
    "nuxt": "Nuxt.js",
    "nuxt.js": "Nuxt.js",
    "nuxtjs": "Nuxt.js",
    "node": "Node.js",
    "node.js": "Node.js",
    "nodejs": "Node.js",
    "express": "Express.js",
    "express.js": "Express.js",
    "expressjs": "Express.js",
    "nest": "NestJS",
    "nest.js": "NestJS",
    "nestjs": "NestJS",
    "dotnet": ".NET",
    "dot net": ".NET",
    ".net": ".NET",
    ".net core": ".NET",
    ".net framework": ".NET",
    "asp.net": "ASP.NET",
    "asp .net": "ASP.NET",
    "asp.net core": "ASP.NET Core",
    "asp .net core": "ASP.NET Core",
    "aspnet core": "ASP.NET Core",
    "ionic framework": "Ionic",
    "ionic": "Ionic",
    "spring": "Spring Boot",
    "spring boot": "Spring Boot",
    "springboot": "Spring Boot",
    "tailwind": "Tailwind CSS",
    "tailwind css": "Tailwind CSS",
    "tailwindcss": "Tailwind CSS",
    "sklearn": "Scikit-learn",
    "scikit-learn": "Scikit-learn",
    "scikit learn": "Scikit-learn",
    "ror": "Ruby on Rails",
    "rails": "Ruby on Rails",
    "ruby on rails": "Ruby on Rails",
    "swiftui": "SwiftUI",
    "swift ui": "SwiftUI",

    # Databases & Data
    "postgres": "PostgreSQL",
    "postgresql": "PostgreSQL",
    "psql": "PostgreSQL",
    "mysql": "MySQL",
    "mssql": "SQL Server",
    "ms sql": "SQL Server",
    "ms sql server": "SQL Server",
    "microsoft sql server": "SQL Server",
    "sql server": "SQL Server",
    "t-sql": "T-SQL",
    "tsql": "T-SQL",
    "mongo": "MongoDB",
    "mongodb": "MongoDB",
    "elastic": "Elasticsearch",
    "elasticsearch": "Elasticsearch",
    "powerbi": "Power BI",
    "power bi": "Power BI",
    "ms power bi": "Power BI",
    "microsoft power bi": "Power BI",

    # Cloud & DevOps
    "aws": "AWS",
    "amazon web services": "AWS",
    "gcp": "GCP",
    "google cloud": "GCP",
    "google cloud platform": "GCP",
    "azure": "Azure",
    "microsoft azure": "Azure",
    "k8s": "Kubernetes",
    "kubernetes": "Kubernetes",
    "docker": "Docker",
    "ci/cd": "CI/CD",
    "cicd": "CI/CD",
    "ci / cd": "CI/CD",
    "github actions": "GitHub Actions",
    "git/github": "Git",

    # Architecture / Concepts / Design
    "rest": "REST API",
    "rest api": "REST API",
    "rest apis": "REST API",
    "restful": "REST API",
    "restful api": "REST API",
    "restful apis": "REST API",
    "graphql": "GraphQL",
    "oop": "OOP",
    "object oriented programming": "OOP",
    "object-oriented programming": "OOP",
    "algorithms": "Algorithms",
    "data structures": "Data Structures",
    "dsa": "Data Structures & Algorithms",
    "data structures and algorithms": "Data Structures & Algorithms",
    "system design": "System Design",
    "software architecture": "Software Architecture",
    "web security": "Web Security",
    "design systems": "Design System",
    "design system": "Design System",
    "ml": "Machine Learning",
    "machine learning": "Machine Learning",
    "dl": "Deep Learning",
    "deep learning": "Deep Learning",
    "nlp": "NLP",
    "natural language processing": "NLP",
    "llm": "LLMs",
    "llms": "LLMs",
    "ui/ux": "UI/UX Design",
    "ux/ui": "UI/UX Design",
    "ux design": "UX Design",
    "ui design": "UI Design",
}

# Slash-separated terms that should STAY intact instead of being split
PRESERVE_SLASH_SKILLS = {
    "ci/cd", "ci / cd", "ui/ux", "ux/ui", "ui/ux design", "shell / bash", "tcp/ip", "http/https", "pl/sql",
}

# Generic non-technical / soft-skill phrases to filter out of hard skills
GENERIC_SKILL_BLOCKLIST = {
    "communication", "communication skills", "teamwork", "team player",
    "problem solving", "problem-solving", "analytical thinking", "critical thinking",
    "time management", "leadership", "english", "arabic", "presentation skills",
    "attention to detail", "self-motivated", "adaptability", "collaboration",
    "multitasking", "interpersonal skills", "organization", "organizational skills",
    "software development", "software engineering", "computer science",
    "information technology", "it", "technology", "programming", "coding",
    "debugging", "troubleshooting", "documentation", "research",
    "microsoft office", "ms office", "office",
}

# Generic roadmap headings that must NOT be matched as concrete skills
GENERIC_ROADMAP_LABELS = {
    "introduction", "learn the basics", "basic syntax", "basics", "overview",
    "getting started", "more exercises", "exercises", "questions to ask",
    "guidelines", "fundamentals", "prerequisites", "summary", "next steps",
    "what is it?", "what is this?", "how to learn", "pick a language",
    "pick a backend language", "learn a framework", "other", "conclusion",
    "installation", "setup", "configuration", "concepts", "advanced",
    "best practices", "tools", "resources", "projects", "testing",
    "security", "deployment", "performance", "architecture", "design",
}

# Direct mapping from canonical skill name (lowercase) -> v3 skill track slug
SKILL_TO_V3_SKILL_TRACK: dict[str, str] = {
    "ai agents": "ai-agents",
    "angular": "angular",
    "api design": "api-design",
    "rest api": "api-design",
    "asp.net": "aspnet-core",
    "asp.net core": "aspnet-core",
    ".net": "aspnet-core",
    "aws": "aws",
    "c": "c",
    "claude code": "claude-code",
    "cloud computing": "cloud-computing",
    "cloudflare": "cloudflare",
    "code review": "code-review",
    "c++": "cpp",
    "css": "css",
    "data structures": "datastructures-and-algorithms",
    "algorithms": "datastructures-and-algorithms",
    "data structures & algorithms": "datastructures-and-algorithms",
    "design system": "design-system",
    "django": "django",
    "docker": "docker",
    "elasticsearch": "elasticsearch",
    "flutter": "flutter",
    "git": "git-github",
    "github": "git-github",
    "go": "golang",
    "graphql": "graphql",
    "html": "html",
    "java": "java",
    "javascript": "javascript",
    "kotlin": "kotlin",
    "kubernetes": "kubernetes",
    "laravel": "laravel",
    "linux": "linux",
    "mongodb": "mongodb",
    "next.js": "nextjs",
    "node.js": "nodejs",
    "php": "php",
    "power bi": "power-bi",
    "prompt engineering": "prompt-engineering",
    "python": "python",
    "pandas": "python-data-analysis",
    "numpy": "python-data-analysis",
    "r": "r-programming",
    "react": "react",
    "react native": "react-native",
    "redis": "redis",
    "ruby": "ruby",
    "ruby on rails": "ruby-on-rails",
    "rust": "rust",
    "scala": "scala",
    "bash": "shell-bash",
    "shell / bash": "shell-bash",
    "spring boot": "spring-boot",
    "sql": "sql",
    "postgresql": "postgresql-dba",
    "swift": "swift-ui",
    "swiftui": "swift-ui",
    "system design": "system-design",
    "terraform": "terraform",
    "typescript": "typescript",
    "vue.js": "vue",
    "wordpress": "wordpress",
}


# ==============================================================================
# 1. Fixed Regex Helper (solves the \b bug for C++, C#, .NET, ASP.NET, etc.)
# ==============================================================================

def build_keyword_pattern(skill: str) -> re.Pattern:
    """
    Builds a safe boundary regex that works for keywords containing punctuation
    like C++, C#, .NET, ASP.NET, Node.js, CI/CD.

    Also prevents 'C' from falsely matching inside 'C++' or 'C#'.
    """
    escaped = re.escape(skill)
    prefix = r"(?<![A-Za-z0-9_])"
    if skill.lower() == "c":
        suffix = r"(?![A-Za-z0-9_+#])"
    elif re.search(r"[A-Za-z0-9_]$", skill):
        suffix = r"(?![A-Za-z0-9_])"
    else:
        suffix = r"(?![A-Za-z0-9_+#])"
    return re.compile(prefix + escaped + suffix, re.IGNORECASE)


# Short / ambiguous English words excluded from unconditional regex union
# (left to the LLM to judge in context to avoid false positives like "go to market")
AMBIGUOUS_UNION_SKILLS = {"c", "r", "go", "swift", "express", "react", "ai"}

_COMPILED_FALLBACK_PATTERNS: list[tuple[str, re.Pattern]] = [
    (kw, build_keyword_pattern(kw)) for kw in FALLBACK_TECH_KEYWORDS
]

_COMPILED_SAFE_UNION_PATTERNS: list[tuple[str, re.Pattern]] = [
    (kw, pat) for kw, pat in _COMPILED_FALLBACK_PATTERNS
    if kw.lower() not in AMBIGUOUS_UNION_SKILLS
]


def _expand_skill_tokens(raw: str) -> list[str]:
    """Splits combined slash pairs like 'JavaScript/TypeScript' or 'HTML/CSS'."""
    cleaned = re.sub(r"\s+", " ", (raw or "")).strip(" \t\r\n,;•-*")
    if not cleaned:
        return []
    low = cleaned.lower()
    if "/" in cleaned and low not in PRESERVE_SLASH_SKILLS:
        parts = [p.strip() for p in cleaned.split("/") if p.strip()]
        if len(parts) == 2 and all(p.lower() in SKILL_ALIASES for p in parts):
            return parts
    return [cleaned]


def normalize_skill(skill: str) -> str | None:
    """Normalizes a skill string to its canonical display form, or None if junk."""
    if not skill or not isinstance(skill, str):
        return None
    cleaned = re.sub(r"\s+", " ", skill).strip(" \t\r\n,;•-*")
    if not cleaned or len(cleaned) > 60:
        return None

    low = cleaned.lower()
    if low in GENERIC_SKILL_BLOCKLIST:
        return None
    if low in SKILL_ALIASES:
        return SKILL_ALIASES[low]
    return cleaned


def deduplicate_skills(skills: list[str]) -> list[str]:
    """Expands slash pairs, normalizes, and case-insensitively deduplicates skills."""
    by_lower: dict[str, str] = {}
    for raw in skills:
        if not isinstance(raw, str):
            continue
        for token in _expand_skill_tokens(raw):
            norm = normalize_skill(token)
            if not norm:
                continue
            low = norm.lower()
            if low not in by_lower:
                by_lower[low] = norm
    return sorted(by_lower.values(), key=lambda s: s.lower())


def extract_safe_regex_skills(text: str) -> list[str]:
    """Extracts unambiguous core tech keywords safely for unioning with LLM results."""
    if not text:
        return []
    found = [skill for skill, pattern in _COMPILED_SAFE_UNION_PATTERNS if pattern.search(text)]
    return deduplicate_skills(found)


def extract_skills_regex(text: str, extra_skills=None) -> list[str]:
    """Fixed regex-based tech skill extractor (works properly for C++, C#, .NET)."""
    found: list[str] = []
    if isinstance(extra_skills, list):
        found.extend(str(s).strip() for s in extra_skills if s)
    elif isinstance(extra_skills, str) and extra_skills.strip():
        found.extend(s.strip() for s in extra_skills.split(",") if s.strip())

    if text:
        for skill, pattern in _COMPILED_FALLBACK_PATTERNS:
            if pattern.search(text):
                found.append(skill)

    return deduplicate_skills(found)


# ==============================================================================
# 2. V3 Roadmap Catalog Loader & Bridge
# ==============================================================================

def _norm_lookup(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _walk_v3_nodes(items: list[dict]):
    for item in items or []:
        yield item
        yield from _walk_v3_nodes(item.get("children") or [])


class RoadmapCatalog:
    """Loads CareerGap v3 ordered_roadmaps.json and bridges job tracks/skills."""

    def __init__(self, roadmaps_file: Path = DEFAULT_V3_ROADMAPS_FILE):
        self.roadmaps_file = Path(roadmaps_file)
        self.role_tracks: dict[str, str] = {}
        self.skill_tracks: dict[str, str] = {}
        self.nodes_by_name: dict[str, list[dict[str, str]]] = {}
        self.loaded = False
        self._load()

    def _load(self) -> None:
        if not self.roadmaps_file.exists():
            return
        data = json.loads(self.roadmaps_file.read_text(encoding="utf-8"))
        for track in data.get("tracks", []):
            if track.get("is_variant"):
                continue
            slug = track.get("track")
            title = track.get("title") or slug
            ttype = track.get("type")
            if ttype == "role":
                self.role_tracks[slug] = title
            elif ttype == "skill":
                self.skill_tracks[slug] = title

            if ttype in ("role", "skill"):
                for field in ("stages", "branches", "background", "checklists"):
                    for node in _walk_v3_nodes(track.get(field) or []):
                        node_id = node.get("id")
                        if not node_id:
                            continue
                        for raw_name in (node.get("label"), node.get("title")):
                            key = _norm_lookup(raw_name)
                            if not key or len(key) < 2 or key in GENERIC_ROADMAP_LABELS:
                                continue
                            entry = {
                                "track": slug,
                                "track_type": ttype,
                                "node_id": node_id,
                                "title": node.get("title") or node.get("label") or "",
                            }
                            bucket = self.nodes_by_name.setdefault(key, [])
                            if not any(b["track"] == slug and b["node_id"] == node_id for b in bucket):
                                bucket.append(entry)
        self.loaded = True

    def valid_role_slugs(self) -> list[str]:
        return sorted(self.role_tracks.keys())

    def link_job(self, skills: list[str], role_tracks: list[str]) -> dict[str, Any]:
        valid_roles = list(dict.fromkeys(r for r in role_tracks if r in self.role_tracks))
        matched_skill_tracks: list[str] = []
        skill_links: list[dict[str, Any]] = []
        seen_skill_tracks: set[str] = set()

        for skill in skills:
            low = _norm_lookup(skill)

            # 1) Direct match to a dedicated v3 skill track (avoid stripping #/+ into "c")
            skill_track_slug = SKILL_TO_V3_SKILL_TRACK.get(low)
            if not skill_track_slug and not any(ch in low for ch in ("#", "+")):
                slug_guess = re.sub(r"[^a-z0-9]+", "-", low).strip("-")
                if slug_guess in self.skill_tracks:
                    skill_track_slug = slug_guess

            if skill_track_slug and skill_track_slug in self.skill_tracks:
                if skill_track_slug not in seen_skill_tracks:
                    seen_skill_tracks.add(skill_track_slug)
                    matched_skill_tracks.append(skill_track_slug)

            # 2) Match to a concrete v3 roadmap node or dedicated skill track
            candidates = self.nodes_by_name.get(low, [])
            chosen = None
            if candidates:
                for cand in candidates:
                    if cand["track"] in valid_roles:
                        chosen = cand
                        break
                if chosen is None and skill_track_slug:
                    for cand in candidates:
                        if cand["track"] == skill_track_slug:
                            chosen = cand
                            break

            if chosen:
                skill_links.append({
                    "skill": skill,
                    "track": chosen["track"],
                    "node_id": chosen["node_id"],
                    "node_title": chosen["title"],
                    "skill_track": skill_track_slug,
                })
            elif skill_track_slug and skill_track_slug in self.skill_tracks:
                skill_links.append({
                    "skill": skill,
                    "track": skill_track_slug,
                    "node_id": None,
                    "node_title": self.skill_tracks[skill_track_slug],
                    "skill_track": skill_track_slug,
                })
            elif candidates:
                role_cands = [c for c in candidates if c["track_type"] == "role"]
                fallback = role_cands[0] if role_cands else candidates[0]
                skill_links.append({
                    "skill": skill,
                    "track": fallback["track"],
                    "node_id": fallback["node_id"],
                    "node_title": fallback["title"],
                    "skill_track": None,
                })

        return {
            "matched_tracks": valid_roles,
            "matched_skill_tracks": matched_skill_tracks,
            "roadmap_skill_links": skill_links,
        }


_CATALOG_SINGLETON: RoadmapCatalog | None = None


def get_roadmap_catalog(roadmaps_file: Path = DEFAULT_V3_ROADMAPS_FILE) -> RoadmapCatalog:
    global _CATALOG_SINGLETON
    if _CATALOG_SINGLETON is None or _CATALOG_SINGLETON.roadmaps_file != Path(roadmaps_file):
        _CATALOG_SINGLETON = RoadmapCatalog(roadmaps_file)
    return _CATALOG_SINGLETON


# ==============================================================================
# 3. Local Ollama Extractor (qwen3.5:4b, structured JSON, think=False)
# ==============================================================================

def _build_extraction_schema(valid_role_slugs: list[str]) -> dict[str, Any]:
    track_item_schema: dict[str, Any] = {"type": "string"}
    if valid_role_slugs:
        track_item_schema["enum"] = valid_role_slugs
    return {
        "type": "object",
        "properties": {
            "is_tech_job": {"type": "boolean"},
            "role_tracks": {
                "type": "array",
                "items": track_item_schema,
            },
            "skills": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "required": ["is_tech_job", "role_tracks", "skills"],
    }


def _build_system_prompt(valid_role_slugs: list[str]) -> str:
    tracks_csv = ", ".join(valid_role_slugs)
    return (
        "You are a precise technical recruiter and job-data extractor for an Egyptian tech career platform.\n"
        "Given a job title and description (English or Arabic), return JSON with:\n"
        "1. is_tech_job: true ONLY if this is a software, IT, data, AI/ML, DevOps, cloud, cybersecurity, QA, "
        "UI/UX, product/tech management, network, ERP/CRM (Odoo/SAP), or embedded systems role. "
        "Return false for non-tech roles (sales, real estate, HR, tenant relations, general admin, finance, medical/lab, etc.).\n"
        "2. role_tracks: 0 to 2 best-matching slugs chosen strictly from this allowed list:\n"
        f"   [{tracks_csv}]\n"
        "   Return [] if is_tech_job is false or no track fits.\n"
        "3. skills: ONLY concrete technical skills, programming languages, frameworks, libraries, databases, "
        "cloud/DevOps tools, protocols, design/QA/BI/ERP software, and core technical concepts EXPLICITLY mentioned "
        "in the job title or description.\n"
        "Rules:\n"
        "- Do NOT guess or infer skills that are not mentioned in the text.\n"
        "- Exclude soft skills (communication, teamwork, problem solving, leadership, English, MS Office).\n"
        "- Return each skill separately (e.g. 'JavaScript' and 'TypeScript', NOT 'JavaScript/TypeScript').\n"
        "- Use standard canonical names: 'PostgreSQL' not 'Postgres', 'React' not 'React.js', 'Node.js' not 'NodeJS', "
        "'Kubernetes' not 'K8s', 'C#' not 'C Sharp', '.NET' not 'DotNet', 'Power BI' not 'PowerBI'.\n"
        "- If is_tech_job is false, return skills: [] and role_tracks: [].\n\n"
        "Examples:\n"
        "Example 1:\n"
        "Title: Senior .NET Backend Developer\n"
        "Description: 4+ years building RESTful APIs with C#, ASP.NET Core, MS SQL Server, Redis, Docker, and Azure. Strong communication skills.\n"
        'Output: {"is_tech_job": true, "role_tracks": ["backend"], "skills": ["C#", "ASP.NET Core", ".NET", "REST API", "SQL Server", "Redis", "Docker", "Azure"]}\n\n'
        "Example 2:\n"
        "Title: UI/UX Designer\n"
        "Description: Design responsive web and mobile apps using Figma, Adobe XD, Design Systems, Prototyping, and Wireframing.\n"
        'Output: {"is_tech_job": true, "role_tracks": ["ux-design", "product-design"], "skills": ["Figma", "Adobe XD", "Design System", "Prototyping", "Wireframing"]}\n\n'
        "Example 3:\n"
        "Title: Tenant Relations Manager\n"
        "Description: Manage mall tenant leases, handle customer complaints, and coordinate facility maintenance.\n"
        'Output: {"is_tech_job": false, "role_tracks": [], "skills": []}'
    )


def check_ollama_available(
    ollama_url: str = DEFAULT_OLLAMA_URL,
    model: str = DEFAULT_OLLAMA_MODEL,
    timeout: int = 5,
) -> tuple[bool, str]:
    """Quick connectivity & model check against the local Ollama daemon."""
    tags_url = ollama_url.rsplit("/api/", 1)[0] + "/api/tags"
    try:
        with urllib.request.urlopen(tags_url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = [m.get("name", "") for m in data.get("models", [])]
        if any(m == model or m.startswith(model + ":") for m in models):
            return True, f"Ollama ready with {model}"
        return False, f"Ollama is running, but model '{model}' not found (available: {models})"
    except Exception as e:
        return False, f"Ollama unreachable at {tags_url}: {e}"


def _truncate_description(desc: str, max_chars: int = DEFAULT_MAX_DESC_CHARS) -> str:
    """Returns desc as-is up to max_chars; otherwise keeps head (2/3) + tail (1/3)."""
    if len(desc) <= max_chars:
        return desc
    head_len = (max_chars * 2) // 3
    tail_len = max_chars - head_len
    return f"{desc[:head_len]}\n...[truncated]...\n{desc[-tail_len:]}"


def extract_job_intelligence(
    title: str,
    description: str,
    extra_skills=None,
    *,
    use_llm: bool = True,
    model: str = DEFAULT_OLLAMA_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    num_ctx: int = DEFAULT_NUM_CTX,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    catalog: RoadmapCatalog | None = None,
) -> dict[str, Any]:
    """
    Extracts structured technical intelligence for a job posting and bridges it
    to the v3 ordered roadmap catalog.
    """
    catalog = catalog or get_roadmap_catalog()
    valid_roles = catalog.valid_role_slugs()

    clean_title = (title or "").strip()
    clean_desc = (description or "").strip()
    if isinstance(extra_skills, list):
        platform_tags = [str(s).strip() for s in extra_skills if s]
    elif isinstance(extra_skills, str) and extra_skills.strip():
        platform_tags = [s.strip() for s in extra_skills.split(",") if s.strip()]
    else:
        platform_tags = []

    if use_llm and (clean_desc or clean_title):
        schema = _build_extraction_schema(valid_roles)
        system_prompt = _build_system_prompt(valid_roles)
        desc_for_llm = _truncate_description(clean_desc)
        user_msg = f"Title: {clean_title}\nDescription:\n{desc_for_llm}"
        if platform_tags:
            user_msg += f"\nPlatform Tags: {', '.join(platform_tags[:25])}"

        payload = {
            "model": model,
            "think": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_msg},
            ],
            "format": schema,
            "stream": False,
            "options": {
                "temperature": 0,
                "num_ctx": num_ctx,
            },
        }

        try:
            req = urllib.request.Request(
                ollama_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            if body.get("done_reason") == "length":
                raise ValueError(f"Ollama response hit context/length limit (num_ctx={num_ctx})")
            raw_content = (body.get("message") or {}).get("content", "")
            parsed = json.loads(raw_content)

            is_tech = bool(parsed.get("is_tech_job", True))
            llm_skills = parsed.get("skills") or []
            llm_tracks = parsed.get("role_tracks") or []

            if is_tech:
                safe_regex_skills = extract_safe_regex_skills(f"{clean_title}\n{clean_desc}")
                merged_skills = deduplicate_skills(list(llm_skills) + safe_regex_skills + platform_tags)
                bridge = catalog.link_job(merged_skills, llm_tracks)
            else:
                merged_skills = []
                bridge = {
                    "matched_tracks": [],
                    "matched_skill_tracks": [],
                    "roadmap_skill_links": [],
                }

            return {
                "is_tech_job": is_tech,
                "skills_and_tools": merged_skills,
                "matched_tracks": bridge["matched_tracks"],
                "matched_skill_tracks": bridge["matched_skill_tracks"],
                "roadmap_skill_links": bridge["roadmap_skill_links"],
                "skills_source": f"llm:{model}",
            }
        except Exception as e:
            print(f"  [!] LLM extraction failed ({e}); falling back to fixed regex.")

    regex_skills = extract_skills_regex(f"{clean_title}\n{clean_desc}", platform_tags)
    bridge = catalog.link_job(regex_skills, [])
    return {
        "is_tech_job": True,
        "skills_and_tools": regex_skills,
        "matched_tracks": bridge["matched_tracks"],
        "matched_skill_tracks": bridge["matched_skill_tracks"],
        "roadmap_skill_links": bridge["roadmap_skill_links"],
        "skills_source": "regex_fallback",
    }
