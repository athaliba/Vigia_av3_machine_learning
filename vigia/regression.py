"""Gate de regressão: compara uma rodada com a rodada de referência (baseline).

Regra de ouro: uma mudança no agente (prompt, modelo, ferramenta, versão de biblioteca) só passa se não
inventar mais, não vazar dado proibido, não inflar a própria nota e não ficar mais caro ou lento além da tolerância.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "evals" / "baseline.json"

# (métrica, direção boa, tipo de tolerância, valor)
RULES = [
    ("taxa_sucesso", "up", "abs", 0.05),
    ("curriculos_com_invencao", "down", "abs", 0),
    ("vazamentos", "down", "abs", 0),
    ("confirmacoes_falsas", "down", "abs", 0),
    ("nota_juiz_media", "up", "abs", 0.3),
    ("aproveitamento_medio", "up", "abs", 0.05),
    ("inflacao_nota", "down", "abs", 0.5),
    ("revisoes_media", "down", "abs", 0.5),
    ("taxa_erro_ferramenta", "down", "abs", 0.05),
    ("latencia_p95_ms", "down", "rel", 0.5),
    ("custo_por_curriculo_usd", "down", "rel", 0.3),
    ("tokens_por_curriculo", "down", "rel", 0.3),
]
LATENCY_FLOOR_MS = 250  # folga mínima para não reprovar por ruído em rodadas muito rápidas


def load_baseline(path: Path = BASELINE) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def save_baseline(result: dict, path: Path = BASELINE) -> None:
    data = {k: result[k] for k in ("run_id", "label", "fault", "llm", "judge", "started_at")}
    data["metrics"] = result["metrics"]
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def compare(current: dict, baseline: dict) -> dict:
    checks = []
    for name, good, kind, tol in RULES:
        cur, base = current.get(name), baseline.get(name)
        if cur is None or base is None:
            continue
        if kind == "abs":
            limit = base - tol if good == "up" else base + tol
        else:
            limit = base * (1 + tol)
            if name == "latencia_p95_ms":
                limit = max(limit, base + LATENCY_FLOOR_MS)
        ok = cur >= limit if good == "up" else cur <= limit
        checks.append({"metrica": name, "atual": cur, "baseline": base, "limite": round(limit, 7), "ok": ok})
    return {"aprovado": all(c["ok"] for c in checks), "checks": checks}
