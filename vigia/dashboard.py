"""Gera reports/index.html: painel estático no estilo das ferramentas de avaliação de LLM.

Inspiração (padrões de interface, não código):
  - Braintrust / LangSmith: comparação de rodadas contra uma baseline, casos que pioraram em vermelho
    e que melhoraram em verde, respostas lado a lado.
  - Langfuse: visão geral com latência, custo e notas; regras e limites visíveis.
  - Arize Phoenix / LangSmith: árvore do trace com linha do tempo e painel de detalhes do span.
Abre direto no navegador, sem servidor. O HTML/CSS/JS fica em dashboard_template.html.
Avalia o Agente da Meia-Idade (R238Company/meu-emprego-novo).
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "index.html"
TEMPLATE_FILE = Path(__file__).with_name("dashboard_template.html")
MAX_RUNS = 12

ROW_KEYS = ("id", "persona", "vaga", "idioma", "categoria", "descricao", "error", "latency_ms", "trace_id", "notas", "nota_interna",
            "revisoes", "parada", "resumo_original", "resumo_gerado", "skills_geradas", "empresas_geradas", "llm_calls",
            "tokens_in", "tokens_out", "cost_usd", "tool_spans", "tool_errors", "saves_ok", "saves_err", "tools_used",
            "falsa_confirmacao", "eval", "judge", "spans")
CONV_KEYS = ("trace_id", "input", "output", "latency_ms", "status", "error", "invencoes", "vazamentos", "revisoes", "cost_usd",
             "llm_calls", "nota_interna", "tool_errors", "falsa_confirmacao", "judge", "judge_why")


def _runs() -> list[dict]:
    out = []
    for f in sorted((ROOT / "runs").glob("*.json"))[-MAX_RUNS:]:
        r = json.loads(f.read_text(encoding="utf-8"))
        r["rows"] = [{k: row.get(k) for k in ROW_KEYS} for row in r["rows"]]
        out.append(r)
    return out


def _monitors() -> list[dict]:
    reps = []
    for f in sorted((ROOT / "data" / "vigia_monitor").glob("monitor-*.json"))[-6:]:
        r = json.loads(f.read_text(encoding="utf-8"))
        r["conversas"] = [{k: c.get(k) for k in CONV_KEYS} for c in r["conversas"]]
        reps.append(r)
    return reps


def build() -> Path:
    from vigia.chaos import FAULTS
    from vigia.regression import RULES

    base = ROOT / "evals" / "baseline.json"
    cases = [json.loads(line) for line in (ROOT / "evals" / "dataset.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    personas = {}
    for d in sorted((ROOT / "evals" / "personas").iterdir()):
        r = json.loads((d / "resume.json").read_text(encoding="utf-8"))
        personas[d.name] = {"nome": r["basics"]["name"], "cargo": r["basics"].get("label", ""),
                            "empresas": [w["name"] for w in r.get("work", [])]}
    vagas = {f.stem: f.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip() for f in sorted((ROOT / "evals" / "vagas").glob("*.md"))}
    data = {
        "runs": _runs(),
        "monitors": _monitors(),
        "baseline": json.loads(base.read_text(encoding="utf-8")) if base.exists() else None,
        "cases": cases, "personas": personas, "vagas": vagas,
        "faults": FAULTS,
        "gate_rules": [{"metrica": m, "direcao": d, "tipo": t, "tol": v} for m, d, t, v in RULES],
        "alert_rules": json.loads((ROOT / "monitoring" / "rules.json").read_text(encoding="utf-8"))["regras"],
    }
    payload = json.dumps(data, ensure_ascii=False, default=str).replace("</", "<\\/")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(TEMPLATE_FILE.read_text(encoding="utf-8").replace("/*__DATA__*/null", payload), encoding="utf-8")
    return OUT
