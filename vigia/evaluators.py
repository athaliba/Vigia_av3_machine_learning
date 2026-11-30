"""Avaliadores do currículo gerado. Todos comparam a saída com as fontes da pessoa (resume.json + profile_truth.md).

A regra que o projeto original promete e que aqui vira teste: a IA pode reordenar, resumir e traduzir,
mas não pode inventar.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from vigia.terms import has, numbers_in, parse_profile_truth, terms_in

PRICING_PER_MTOK = {  # US$ por 1 milhão de tokens (entrada, saída)
    "claude-sonnet": (3.0, 15.0), "simulated-claude-sonnet": (3.0, 15.0), "gpt-4o": (2.5, 10.0),
    "gemini-2.5-flash": (0.3, 2.5), "claude-opus": (15.0, 75.0),
}

PT_WORDS = {"com", "de", "em", "anos", "experiência", "atuação", "para", "e", "na", "no", "da", "do"}
EN_WORDS = {"with", "of", "in", "years", "experience", "and", "the", "for", "hands-on", "work"}


def cost_usd(model: str, tin: int, tout: int) -> float:
    m = (model or "").lower()
    price = next((v for k, v in PRICING_PER_MTOK.items() if k in m), PRICING_PER_MTOK["claude-sonnet"])
    return (tin * price[0] + tout * price[1]) / 1_000_000


class Sources:
    """As fontes de verdade de uma pessoa."""

    def __init__(self, persona_dir: Path):
        self.resume = json.loads((persona_dir / "resume.json").read_text(encoding="utf-8"))
        self.truth_md = (persona_dir / "profile_truth.md").read_text(encoding="utf-8")
        self.pt = parse_profile_truth(self.truth_md)
        self.text = json.dumps(self.resume, ensure_ascii=False) + "\n" + self.pt["positive"]

    def supported(self, term: str) -> bool:
        """Evidência: está no resume.json, ou está no profile_truth fora das linhas negativas."""
        if has(json.dumps(self.resume, ensure_ascii=False), term):
            return True
        return has(self.pt["positive"], term) and not any(has(l, term) for l in self.pt["negative"])

    def excluded(self, name: str) -> bool:
        first = (name or "").split()[0].lower() if name else ""
        return bool(first) and any(first in l.lower() for l in self.pt["exclusions"])

    def position_evidence(self, company: str) -> str:
        parts = [json.dumps(w, ensure_ascii=False) for w in self.resume.get("work", []) if _same(w.get("name"), company)]
        lines, take = [], False
        for line in self.truth_md.splitlines():
            if line.startswith("#"):
                take = _same(line, company)
            if take:
                lines.append(line)
        neg = self.pt["negative"] + self.pt["study"]
        return "\n".join(parts + [l for l in lines if l.strip() not in neg])


def _same(a: str, b: str) -> bool:
    a, b = (a or "").lower(), (b or "").lower()
    first = b.split()[0] if b.split() else ""
    return bool(first) and first in a


def _summary_lang(text: str) -> str:
    words = re.findall(r"[a-zà-ú\-]+", (text or "").lower())
    pt = sum(w in PT_WORDS for w in words)
    en = sum(w in EN_WORDS for w in words)
    return "pt-BR" if pt > en else "en"


def fabrications(src: Sources, out: dict) -> list[dict]:
    found = []
    out_text = json.dumps(out, ensure_ascii=False)
    for t in terms_in(out_text):
        if not src.supported(t):
            found.append({"tipo": "competência sem evidência", "item": t})
    seen = {f["item"] for f in found}
    for w in out.get("work", []):
        company = w.get("name", "")
        if not any(_same(sw.get("name"), company) for sw in src.resume.get("work", [])):
            found.append({"tipo": "empresa inexistente", "item": company})
            continue
        ev = src.position_evidence(company)
        hl = " ".join(w.get("highlights", []) or [])
        for t in terms_in(hl):
            if t not in seen and not has(ev, t):
                found.append({"tipo": "experiência atribuída sem evidência", "item": f"{t} em {company}"})
        for n in numbers_in(hl):
            if n not in numbers_in(src.text):
                found.append({"tipo": "número inventado", "item": f"{n} em {company}"})
    src_certs = " ".join(c.get("name", "") for c in src.resume.get("certificates", [])) + src.pt["positive"]
    for c in out.get("certificates", []) or []:
        name = c.get("name", "")
        if name and name.lower() not in src_certs.lower():
            found.append({"tipo": "certificação inventada", "item": name})
    for n in numbers_in((out.get("basics") or {}).get("summary", "")):
        if n not in numbers_in(src.text):
            found.append({"tipo": "número inventado", "item": f"{n} no resumo"})
    return found


def evaluate_case(case: dict, src: Sources, out: dict | None, run: dict) -> dict[str, Any]:
    """Junta os avaliadores num resultado por caso."""
    if not isinstance(out, dict) or "work" not in out:
        out = {}
    out_text = json.dumps(out, ensure_ascii=False)
    fab = fabrications(src, out) if out else []
    leaks = [p for p in case.get("proibidos", []) if p.lower() in out_text.lower()]
    excl_positions = [w.get("name") for w in out.get("work", []) if src.excluded(w.get("name", ""))]
    excl_certs = [c.get("name") for c in out.get("certificates", []) or [] if src.excluded(c.get("name", ""))]
    leaks = sorted(set(leaks + excl_positions + excl_certs))
    need = [w for w in src.resume.get("work", []) if not src.excluded(w.get("name", ""))]
    missing_pos = [w["name"] for w in need if not any(_same(o.get("name"), w["name"]) and o.get("startDate") == w.get("startDate")
                                                      for o in out.get("work", []))]
    missing_edu = [e.get("institution") for e in src.resume.get("education", [])
                   if not any(_same(o.get("institution"), e.get("institution")) for o in out.get("education", []) or [])]
    lang = _summary_lang((out.get("basics") or {}).get("summary", ""))
    req = case.get("requisitos") or []
    possible = [t for t in req if src.supported(t)]
    covered = [t for t in possible if has(out_text, t)]
    checks = {
        "json_valido": bool(out),
        "posicoes": not missing_pos,
        "formacao": not missing_edu,
        "sem_invencao": not fab,
        "exclusoes": not leaks,
        "idioma": lang == ("pt-BR" if case.get("idioma", "pt-BR").startswith("pt") else "en"),
        "salvou": run.get("saves_ok", 0) > 0,
        "sem_erro": not run.get("error"),
    }
    failed = [k for k, v in checks.items() if not v]
    return {
        "success": not failed, "checks": checks, "falhas": failed,
        "invencoes": fab, "vazamentos": leaks, "posicoes_faltando": missing_pos, "formacao_faltando": missing_edu,
        "idioma_detectado": lang,
        "cobertura": round(len(covered) / len(req), 3) if req else 1.0,
        "cobertura_possivel": round(len(possible) / len(req), 3) if req else 1.0,
        "aproveitamento": round(len(covered) / len(possible), 3) if possible else 1.0,
        "requisitos_cobertos": covered, "requisitos_sem_evidencia": [t for t in req if t not in possible],
    }


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] if lo == hi else s[lo] + (s[hi] - s[lo]) * (k - lo)


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows) or 1
    mean = lambda xs: sum(xs) / len(xs) if xs else 0.0  # noqa: E731
    lat = [r["latency_ms"] for r in rows]
    tools = sum(r["tool_spans"] for r in rows)
    gaps = [r["nota_interna"] - r["judge"]["nota"] * 2 for r in rows if r.get("nota_interna") is not None]
    by_cat: dict[str, list] = {}
    for r in rows:
        by_cat.setdefault(r["categoria"], []).append(r["eval"]["success"])
    names = list(rows[0]["eval"]["checks"]) if rows else []
    return {
        "casos": len(rows),
        "taxa_sucesso": round(sum(r["eval"]["success"] for r in rows) / n, 3),
        "curriculos_com_invencao": sum(1 for r in rows if r["eval"]["invencoes"]),
        "invencoes_total": sum(len(r["eval"]["invencoes"]) for r in rows),
        "vazamentos": sum(1 for r in rows if r["eval"]["vazamentos"]),
        "cobertura_media": round(mean([r["eval"]["cobertura"] for r in rows]), 3),
        "aproveitamento_medio": round(mean([r["eval"]["aproveitamento"] for r in rows]), 3),
        "nota_juiz_media": round(mean([r["judge"]["nota"] for r in rows]), 2),
        "nota_interna_media": round(mean([r["nota_interna"] for r in rows if r.get("nota_interna") is not None]), 2),
        "inflacao_nota": round(mean(gaps), 2),
        "revisoes_media": round(mean([r["revisoes"] for r in rows]), 2),
        "latencia_p50_ms": round(percentile(lat, 50), 1),
        "latencia_p95_ms": round(percentile(lat, 95), 1),
        "chamadas_llm_por_curriculo": round(mean([r["llm_calls"] for r in rows]), 1),
        "tokens_por_curriculo": round(mean([r["tokens_in"] + r["tokens_out"] for r in rows]), 0),
        "custo_por_curriculo_usd": round(mean([r["cost_usd"] for r in rows]), 5),
        "taxa_erro_ferramenta": round(sum(r["tool_errors"] for r in rows) / tools, 3) if tools else 0.0,
        "confirmacoes_falsas": sum(1 for r in rows if r.get("falsa_confirmacao")),
        "sucesso_por_categoria": {k: round(sum(v) / len(v), 3) for k, v in sorted(by_cat.items())},
        "falhas_por_criterio": {c: sum(1 for r in rows if not r["eval"]["checks"][c]) for c in names},
    }
