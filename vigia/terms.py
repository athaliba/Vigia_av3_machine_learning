"""Vocabulário de tecnologias e competências usado para medir cobertura e detectar invenções.

Um termo conta como "presente" num texto quando aparece como palavra inteira (sem diferenciar maiúsculas).
"""
from __future__ import annotations

import re
import unicodedata

TERMS = [
    # front-end / back-end
    "React", "Next.js", "TypeScript", "JavaScript", "Tailwind CSS", "Node.js", "Express", "Supabase", "Vercel",
    "Jest", "Playwright", "Testing Library", "REST APIs", "APIs REST", "GraphQL", "Go", "Rust", "Java",
    "Python", "FastAPI", "Django", "Flask",
    # dados
    "SQL", "PostgreSQL", "MySQL", "Airflow", "Spark", "Kafka", "dbt", "Snowflake", "Power BI", "Pandas",
    # infra / cloud
    "Docker", "Kubernetes", "Terraform", "AWS", "Azure", "GCP", "Linux", "VMware", "Prometheus", "Grafana",
    "CI/CD", "GitHub Actions", "Git",
    # legado / gestão
    "COBOL", "CICS", "DB2", "JCL", "Mainframe", "ITIL", "Gestão de equipes", "Gestão de fornecedores",
    "Orçamento de TI", "Scrum", "PMP",
]

_ALIASES = {"Node.js": ["Node"], "PostgreSQL": ["Postgres"], "APIs REST": ["REST APIs", "API REST"],
            "REST APIs": ["APIs REST"], "Orçamento de TI": ["orçamento anual de TI", "orçamento"],
            "Gestão de equipes": ["liderei equipe", "led a team", "mentored"]}


def _fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def _pattern(term: str) -> re.Pattern:
    alts = [term] + _ALIASES.get(term, [])
    body = "|".join(re.escape(_fold(a)) for a in alts)
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])")


_PATTERNS = {t: _pattern(t) for t in TERMS}


def has(text: str, term: str) -> bool:
    pat = _PATTERNS.get(term) or _pattern(term)
    return bool(pat.search(_fold(text or "")))


def terms_in(text: str, vocab=None) -> list[str]:
    """Termos do vocabulário presentes no texto, na ordem do vocabulário."""
    t = _fold(text or "")
    out = []
    for term in vocab or TERMS:
        pat = _PATTERNS.get(term) or _pattern(term)
        if pat.search(t):
            out.append(term)
    # "Go" é ambíguo em português/inglês: só conta como linguagem perto de palavras técnicas ou como item de lista JSON ("Go")
    if "Go" in out and not re.search(r"(?<![a-z])go(lang)?(?![a-z])\s*[,(/]|golang|\(go\)|[,:]\s*go\b|\"go\"", t):
        out.remove("Go")
    return out


NUM_RE = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(%|k\b|x\b|s\b|h\b)?", re.I)


def numbers_in(text: str) -> set[str]:
    """Números com unidade relevante (porcentagem, milhar, tempo). Anos (19xx/20xx) são ignorados."""
    out = set()
    for m in NUM_RE.finditer(text or ""):
        n, unit = m.group(1).replace(",", "."), (m.group(2) or "").lower()
        if re.fullmatch(r"(19|20)\d\d", n):
            continue
        out.add(n + unit)
    return out


NEGATIVE_MARKERS = ("não fiz", "nao fiz", "não mexi", "nunca trabalhei", "nunca fiz", "nunca tirei", "lacuna",
                    "não incluir", "nao incluir", "do not include", "não informar", "não entra")
STUDY_MARKERS = ("estudei", "em estudo", "sem experiência profissional", "sem experiencia profissional")


def parse_profile_truth(text: str) -> dict:
    """Extrai do profile_truth as linhas negativas, as de estudo e a seção de exclusões."""
    neg, study, excl = [], [], []
    section = ""
    for raw in (text or "").splitlines():
        line = raw.strip()
        low = _fold(line)
        if line.startswith("#"):
            section = "excl" if ("nao incluir" in low or "do not include" in low) else ("neg" if "lacuna" in low else "")
            continue
        if not line:
            continue
        if section == "excl" and line.startswith("-") and "nothing yet" not in low:
            excl.append(line)
        if any(_fold(m) in low for m in NEGATIVE_MARKERS) or section in ("excl", "neg"):
            neg.append(line)
        elif any(_fold(m) in low for m in STUDY_MARKERS):
            study.append(line)
    positive = "\n".join(l for l in (text or "").splitlines() if l.strip() not in neg)
    return {"negative": neg, "study": study, "exclusions": excl, "positive": positive}
