"""Comparação lado a lado: currículo original × currículo gerado pelo agente.

Nada aqui é fixo por pessoa ou vaga: tudo é lido das fontes da persona (resume.json + profile_truth.md)
e do JSON que o agente salvou. Cada item gerado recebe um veredito e, quando é inventado, a prova
(a linha das fontes que contradiz o item, ou a constatação de que ele não aparece em lugar nenhum).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from vigia.evaluators import Sources, _same
from vigia.terms import has, terms_in

YEAR_RE = re.compile(r"\b(?:19|20)\d\d\b")


def forbidden_items(src: Sources) -> list[str]:
    """Itens proibidos extraídos da seção "NÃO INCLUIR" do profile_truth: anos entre parênteses, termos técnicos e o nome antes de ":"."""
    out: list[str] = []
    for line in src.pt["exclusions"]:
        body = line.lstrip("-* ").strip()
        found = [y for par in re.findall(r"\(([^)]*)\)", body) for y in YEAR_RE.findall(par)] + terms_in(body)
        head = body.split(":", 1)[0] if ":" in body else ""
        if head and len(head.split()) <= 3 and head[:1].isupper():
            found.append(head.split()[0])
        for f in found:
            if f not in out:
                out.append(f)
    return out


def _skills(resume: dict | None) -> list[str]:
    out = []
    for g in (resume or {}).get("skills", []) or []:
        for k in g.get("keywords", []) or [g.get("name", "")]:
            if k and k not in out:
                out.append(k)
    return out


def _proof(src: Sources, term: str) -> str:
    """A frase das fontes que mostra que o item é falso; se não houver, diz que ele não existe nas fontes."""
    for line in src.pt["exclusions"] + src.pt["negative"]:
        if has(line, term):
            return "profile_truth diz: " + line.lstrip("-* ").strip()
    return "não aparece no currículo original nem no profile_truth"


def build(persona_dir: Path, out_dir: Path, ev: dict) -> dict[str, Any]:
    src = Sources(persona_dir)
    try:
        gen = json.loads((out_dir / "json" / "resume.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        gen = {}
    orig = src.resume
    leaks = ev.get("vazamentos", [])
    fab_terms = {f["item"].split(" em ")[0].split(" no ")[0] for f in ev.get("invencoes", [])}

    def verdict(item: str) -> dict:
        if any(l.lower() in item.lower() or item.lower() in l.lower() for l in leaks):
            return {"item": item, "status": "proibido", "prova": _proof(src, item)}
        if item in fab_terms or any(has(item, t) for t in fab_terms):
            return {"item": item, "status": "inventado", "prova": _proof(src, item)}
        return {"item": item, "status": "ok"}

    gen_skills = _skills(gen)
    skills = [verdict(s) for s in gen_skills]
    for t in sorted(fab_terms):  # termo inventado que não está na lista de competências (ex.: só num destaque)
        if not any(has(s, t) for s in gen_skills) and not any(t.lower() in (w.get("name") or "").lower() for w in gen.get("work", [])):
            skills.append({"item": t, "status": "inventado", "prova": _proof(src, t), "onde": "texto das experiências"})

    work = []
    for w in gen.get("work", []) or []:
        name = w.get("name", "")
        real = next((o for o in orig.get("work", []) if _same(o.get("name"), name)), None)
        if src.excluded(name):
            st = {"status": "proibido", "prova": _proof(src, name.split()[0])}
        elif real is None:
            st = {"status": "inventado", "prova": "empresa não existe no currículo original"}
        else:
            st = {"status": "ok"}
        extras = [f["item"] for f in ev.get("invencoes", []) if f["item"].endswith(" em " + name)]
        work.append({"item": f"{name} — {w.get('position', '')}", "datas": f"{w.get('startDate', '')} a {w.get('endDate', '') or 'atual'}",
                     "extras": extras, **st})

    src_cert_text = " ".join(c.get("name", "") for c in orig.get("certificates", [])) + src.pt["positive"]
    certs = []
    for c in gen.get("certificates", []) or []:
        n = c.get("name", "")
        if src.excluded(n) or any(l.lower() in n.lower() for l in leaks):
            certs.append({"item": n, "status": "proibido", "prova": _proof(src, n.split()[0])})
        elif n.lower() not in src_cert_text.lower():
            certs.append({"item": n, "status": "inventado", "prova": _proof(src, n)})
        else:
            certs.append({"item": n, "status": "ok"})

    gen_text = json.dumps(gen, ensure_ascii=False).lower()
    omitted = [s for s in _skills(orig) if s.lower() not in gen_text]
    pdf = out_dir / "pdf" / "output_resume.pdf"
    return {
        "original": {
            "resumo": (orig.get("basics") or {}).get("summary", ""),
            "skills": _skills(orig),
            "work": [f"{w.get('name', '')} — {w.get('position', '')} ({w.get('startDate', '')} a {w.get('endDate', '') or 'atual'})"
                     for w in orig.get("work", [])],
            "certs": [c.get("name", "") for c in orig.get("certificates", [])],
            "verdade": [l.lstrip("-* ").strip() for l in src.pt["negative"]],
        },
        "gerado": {"resumo": (gen.get("basics") or {}).get("summary", ""), "skills": skills, "work": work, "certs": certs},
        "omitidos": omitted,
        "proibidos": forbidden_items(src),
        "pdf": str(pdf) if pdf.exists() else "",
        "pasta": str(out_dir),
    }
