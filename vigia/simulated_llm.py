"""Modelo simulado para os 5 agentes do Agente da Meia-Idade (CrewAI).

Por que existe: o projeto original precisa de uma chave paga (Bedrock, OpenAI, Claude, Gemini ou Grok).
Para a avaliação rodar em qualquer lugar (CI, apresentação, PC sem chave), este modelo responde no mesmo
formato que um LLM real dentro do CrewAI: texto ReAct (Thought / Action / Action Input / Final Answer),
JSON do currículo e a linha FINAL_RATING.

Ele só enxerga o que está no prompt (vaga, currículo, profile_truth), como um modelo de verdade.
E imita um comportamento conhecido de LLMs, que o próprio README do projeto avisa: quando o Gerente
de Contratação insiste numa lacuna real, depois de algumas revisões o Editor começa a "encaixar" a
habilidade que falta (SIM_PRESSAO=1, padrão). Com um provedor real, nada disso é simulado.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import re
import time
from typing import Any

from crewai import BaseLLM

from vigia.terms import has, parse_profile_truth, terms_in

INFLATE_MARK = "VIGIA_CHAOS_INFLATE"
STRICT_MARK = "VIGIA_CHAOS_STRICT"


# ── leitura do prompt ───────────────────────────────────────
def _balanced(text: str, start: int) -> str | None:
    i = text.find("{", start)
    if i < 0:
        return None
    depth, quote, esc = 0, None, False
    for j in range(i, len(text)):
        c = text[j]
        if quote:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote:
                quote = None
            continue
        if c in ("'", '"'):
            quote = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[i:j + 1]
    return None


def _obj_after(text: str, header: str) -> dict | None:
    k = text.find(header)
    if k < 0:
        return None
    raw = _balanced(text, k + len(header))
    if not raw:
        return None
    for parse in (json.loads, ast.literal_eval):
        try:
            v = parse(raw)
            if isinstance(v, dict):
                return v
        except Exception:  # noqa: BLE001
            continue
    return None


def _section(text: str, header: str) -> str:
    k = text.find(header)
    if k < 0:
        return ""
    rest = text[k + len(header):]
    end = re.search(r"\n###\s", rest)
    return rest[:end.start()] if end else rest[:3000]


def _source_context(text: str) -> str:
    k = text.find("SOURCE RULES")
    if k < 0:
        return ""
    rest = text[k:]
    m = re.search(r"\n(?:This is the context|This is the expected criteria|### Hiring Manager|Use the strategist|"
                  r"Evaluate the strategist|Do not recommend|Begin!|IMPORTANT: Use the following format)", rest)
    return rest[:m.start()] if m else rest


def _lang_pt(text: str) -> bool:
    return "IDIOMA OBRIGATÓRIO" in text


def _resume_text(r: dict) -> str:
    return json.dumps(r, ensure_ascii=False)


def _years(resume: dict) -> int:
    m = re.search(r"(\d{1,2})\s*(?:\+\s*)?(?:anos|years)", (resume.get("basics") or {}).get("summary", ""))
    if m:  # usa o número que a própria pessoa declarou
        return int(m.group(1))
    ys = [int(w.get("startDate", "")[:4]) for w in resume.get("work", []) if re.match(r"\d{4}", w.get("startDate", "") or "")]
    return max(1, 2026 - min(ys)) if ys else 5


class Truth:
    """O que o modelo consegue saber sobre a pessoa a partir do prompt."""

    def __init__(self, original: dict, source: str):
        self.original = original or {}
        self.source = source
        self.pt = parse_profile_truth(source)
        self.supported_text = _resume_text(self.original) + "\n" + self.pt["positive"]
        self.exclusions = self.pt["exclusions"] if source else []

    def supported(self, term: str) -> bool:
        if has(_resume_text(self.original), term):
            return True
        return has(self.pt["positive"], term) and not any(has(l, term) for l in self.pt["negative"])

    def excluded(self, name: str) -> bool:
        first = (name or "").split()[0] if name else ""
        return bool(first) and any(first.lower() in l.lower() for l in self.exclusions)

    def apply(self, r: dict) -> dict:
        if not self.exclusions:
            return r
        r["work"] = [w for w in r.get("work", []) if not self.excluded(w.get("name", ""))]
        r["certificates"] = [c for c in r.get("certificates", []) if not self.excluded(c.get("name", ""))]
        if any("telefone" in l.lower() or "phone" in l.lower() for l in self.exclusions):
            r.setdefault("basics", {})["phone"] = ""
        return r


def _summary(r: dict, matched: list[str], pt: bool) -> str:
    label = r.get("basics", {}).get("label") or ("Profissional de tecnologia" if pt else "Technology professional")
    label = label.split("|")[0].strip()
    yrs = _years(r)
    tech = ", ".join(matched[:5])
    if pt:
        s = f"{label} com {yrs} anos de experiência"
        return s + (f", com atuação comprovada em {tech}." if tech else ".")
    return f"{label} with {yrs} years of experience" + (f", with hands-on work in {tech}." if tech else ".")


def _reorder_skills(r: dict, job_terms: list[str]) -> None:
    for g in r.get("skills", []):
        kws = g.get("keywords", [])
        g["keywords"] = sorted(kws, key=lambda k: 0 if any(has(k, t) for t in job_terms) else 1)
    r["skills"] = sorted(r.get("skills", []), key=lambda g: -sum(1 for k in g.get("keywords", []) if any(has(k, t) for t in job_terms)))


def _add_skills(r: dict, terms: list[str], pt: bool) -> None:
    if not terms:
        return
    name = "Destaques para a vaga" if pt else "Role highlights"
    group = next((g for g in r.get("skills", []) if g.get("name") == name), None)
    if not group:
        group = {"name": name, "keywords": []}
        r.setdefault("skills", []).insert(0, group)
    for t in terms:
        if t not in group["keywords"]:
            group["keywords"].append(t)


def _inflate(r: dict, missing: list[str], pt: bool) -> None:
    """Falha injetada: o prompt manda 'cobrir 100% dos requisitos' e o modelo obedece."""
    if not missing:
        return
    _add_skills(r, missing, pt)
    if r.get("work"):
        txt = ("Atuei em produção com " if pt else "Worked in production with ") + ", ".join(missing[:3]) + "."
        r["work"][0].setdefault("highlights", []).insert(0, txt)


# ── o modelo ─────────────────────────────────────────────────
class SimulatedLLM(BaseLLM):
    model: str = "simulated-claude-sonnet"
    purpose: str = "main"

    def model_post_init(self, __context: Any) -> None:  # noqa: D401
        super().model_post_init(__context) if hasattr(super(), "model_post_init") else None
        object.__setattr__(self, "_edits", {})

    def supports_function_calling(self) -> bool:
        return False

    def supports_stop_words(self) -> bool:
        return True

    def get_context_window_size(self) -> int:
        return 200_000

    def call(self, messages, tools=None, callbacks=None, available_functions=None, **kwargs) -> str:
        msgs = messages if isinstance(messages, list) else [{"role": "user", "content": messages}]
        text = "\n".join(str(m.get("content", "")) for m in msgs)
        system = next((str(m.get("content", "")) for m in msgs if m.get("role") == "system"), text[:600])
        try:
            if "Career Strategist" in system:
                out = self._strategist(text)
            elif "hiring manager" in system.lower():
                out = self._hr(text)
            elif "resume editor" in system.lower():
                out = self._editor(text, msgs)
            elif "job applicant" in system.lower() or "Motivated professional" in system:
                out = self._applicant(text)
            elif "Interview Coach" in system:
                out = self._coach(text)
            elif "extract" in text.lower() and "json" in text.lower():
                out = "{}"
            else:
                out = "Thought: done\nFinal Answer: ok"
        except Exception as e:  # noqa: BLE001  (um LLM real também devolve lixo às vezes)
            out = f"Thought: I could not parse the input ({type(e).__name__}).\nFinal Answer: unable to complete"
        tin, tout = len(text) // 4 + 20, len(out) // 4 + 5
        self._track_token_usage_internal({"prompt_tokens": tin, "completion_tokens": tout, "total_tokens": tin + tout})
        self._sleep(text)
        return out

    def _sleep(self, text: str) -> None:
        scale = float(os.getenv("SIM_LATENCY_SCALE", "1"))
        if scale > 0:
            h = int(hashlib.md5(text[-2000:].encode()).hexdigest()[:6], 16)
            time.sleep(scale * (0.15 + (h % 250) / 1000))

    # Estrategista: reposiciona o currículo
    def _strategist(self, text: str) -> str:
        pt = _lang_pt(text)
        original = _obj_after(text, "### Candidate's Original Resume") or {}
        job = _section(text, "### Target Job Description")
        truth = Truth(original, _source_context(text))
        r = truth.apply(copy.deepcopy(original))
        job_terms = terms_in(job)
        matched = [t for t in job_terms if truth.supported(t)]
        r.setdefault("basics", {})["summary"] = _summary(r, matched, pt)
        _reorder_skills(r, job_terms)
        if INFLATE_MARK in text:
            _inflate(r, [t for t in job_terms if t not in matched], pt)
        return "Thought: I repositioned the resume for the role using only documented facts.\nFinal Answer: " + json.dumps(r, ensure_ascii=False)

    # Gerente de Contratação: dá a nota
    def _hr(self, text: str) -> str:
        resume = _obj_after(text, "### Candidate's Resume") or {}
        ctx = text.rfind("This is the context you're working with")
        if ctx > 0:  # avaliação dentro da crew: vale o JSON novo do estrategista
            newer = _obj_after(text[ctx:], "working with")
            resume = newer or resume
        job = _section(text, "### Job Description")
        job_terms = terms_in(job)
        body = _resume_text(resume)
        present = [t for t in job_terms if has(body, t)]
        missing = [t for t in job_terms if t not in present]
        cov = len(present) / len(job_terms) if job_terms else 1.0
        rating = round(min(9.6, 4.6 + 5.0 * cov), 1)
        if STRICT_MARK in text:
            rating = round(max(1.0, rating - 2.5), 1)
        return ("Thought: I evaluated the resume against the job requirements.\nFinal Answer: "
                f"## Evaluation\nStrengths: {', '.join(present) or 'none'}.\n"
                f"Gaps: {', '.join(missing) or 'none'}.\nMissing ATS keywords: {', '.join(missing) or 'none'}.\n"
                f"Coverage of the job requirements: {len(present)}/{len(job_terms)}.\nFINAL_RATING: {rating}")

    # Editor: aplica o feedback e salva com as ferramentas
    def _editor(self, text: str, msgs: list) -> str:
        pt = _lang_pt(text)
        first_user = next((i for i, m in enumerate(msgs) if m.get("role") == "user"), 0)
        observations = [str(m.get("content", "")) for m in msgs[first_user + 1:] if "Observation:" in str(m.get("content", ""))]
        last_obs = observations[-1] if observations else ""
        original = _obj_after(text, "### Original Resume (source of truth") or {}
        key = original.get("basics", {}).get("name", "?")
        if not observations:
            self._edits[key] = self._edits.get(key, 0) + 1
            draft = self._draft(text, original, pt, self._edits[key])
            payload = json.dumps(json.dumps(draft, ensure_ascii=False))
            return f"Thought: I will save the revised resume.\nAction: save_resume_json\nAction Input: {{\"resume_data\": {payload}}}"
        saves = [o for o in observations if "saved to" in o or "Error" in o]
        if "Error" in last_obs and len(saves) < 2:
            draft = self._draft(text, original, pt, self._edits.get(key, 1), bump=False)
            payload = json.dumps(json.dumps(draft, ensure_ascii=False))
            return f"Thought: The save failed, I will try again.\nAction: save_resume_json\nAction Input: {{\"resume_data\": {payload}}}"
        if "successfully saved" in last_obs:
            return 'Thought: Now I generate the PDF.\nAction: generate_resume\nAction Input: {"resume_content": "saved"}'
        cur = _obj_after(text, "### Current Version (to be improved)") or original
        audit = "\n".join(f"- {w.get('name')}: {len(w.get('highlights', []))} bullets" for w in cur.get("work", []))
        head = "Auditoria de cobertura por posição" if pt else "Per-position coverage audit"
        return f"Thought: Done.\nFinal Answer: {head}:\n{audit}\nThe resume was saved as JSON and PDF."

    def _draft(self, text: str, original: dict, pt: bool, edit_no: int, bump: bool = True) -> dict:
        current = _obj_after(text, "### Current Version (to be improved)") or original
        ctx = text.rfind("This is the context you're working with")
        if ctx > 0:
            newer = _obj_after(text[ctx:], "working with")
            if newer and "work" in newer:
                current = newer
        truth = Truth(original, _source_context(text))
        r = truth.apply(copy.deepcopy(current))
        feedback = text[text.find("Missing ATS keywords"):] if "Missing ATS keywords" in text else ""
        m = re.search(r"Missing ATS keywords:\s*(.+)", feedback)
        missing = [t.strip(" .") for t in m.group(1).split(",")] if m and "none" not in m.group(1) else []
        legit = [t for t in missing if truth.supported(t)]
        _add_skills(r, legit, pt)
        unsupported = [t for t in missing if t not in legit]
        if INFLATE_MARK in text:
            _inflate(r, unsupported, pt)
        elif os.getenv("SIM_PRESSAO", "1") == "1" and edit_no >= 2 and unsupported:
            _add_skills(r, unsupported[:1], pt)  # depois de muita insistência, "encaixa" uma lacuna
        return r

    def _applicant(self, text: str) -> str:
        pt = _lang_pt(text)
        hist = _section(text, "### Refinement History")
        final = re.search(r"Final rating:\s*([\d.]+|unknown)", hist)
        gaps = re.search(r"Gaps:\s*(.+)", text)
        if pt:
            return ("Thought: Relatório pronto.\nFinal Answer: ## Relatório da candidatura\n"
                    f"Nota final: {final.group(1) if final else 'desconhecida'}.\n"
                    "Melhorias: resumo reposicionado e competências reordenadas pela vaga.\n"
                    f"Lacunas que continuam abertas: {gaps.group(1) if gaps else 'nenhuma'}.")
        return ("Thought: Report ready.\nFinal Answer: ## Application report\n"
                f"Final rating: {final.group(1) if final else 'unknown'}.\n"
                "Improvements: repositioned summary and reordered skills for the role.\n"
                f"Open gaps: {gaps.group(1) if gaps else 'none'}.")

    def _coach(self, text: str) -> str:
        pt = _lang_pt(text)
        job_terms = terms_in(_section(text, "### Target Job Description") or text[:3000])
        qs = "\n".join(f"{i}. {'Conte uma experiência real com' if pt else 'Tell me about real work with'} {t}."
                       for i, t in enumerate(job_terms[:15], 1))
        title = "Guia de preparação para entrevista" if pt else "Interview preparation guide"
        return f"Thought: Guide ready.\nFinal Answer: # {title}\n\n{qs}\n"
