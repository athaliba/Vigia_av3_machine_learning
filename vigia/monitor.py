"""Monitoramento: lê os traces de produção (JSONL), calcula as métricas da janela e dispara alertas.

Não precisa de servidor: a fonte é o mesmo arquivo que o OpenTelemetry grava. Notificação: console,
data/vigia_alerts.jsonl e, se VIGIA_WEBHOOK_URL estiver definido, um POST compatível com Slack e Discord.
"""
from __future__ import annotations

import json
import os
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from vigia.evaluators import percentile

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "monitoring" / "rules.json"
ALERTS = ROOT / "data" / "vigia_alerts.jsonl"


def load_spans(files: list[Path]) -> list[dict]:
    spans = []
    for f in files:
        for line in Path(f).read_text(encoding="utf-8").splitlines():
            if line.strip():
                spans.append(json.loads(line))
    return spans


def conversations(spans: list[dict]) -> list[dict]:
    judge = {s["attributes"].get("vigia.trace_id"): s for s in spans if s["name"] == "evaluation"}
    convs = []
    for s in spans:
        if s["name"] != "curriculo" or s["parent_id"]:
            continue
        a, j = s["attributes"], judge.get(s["trace_id"])
        convs.append({
            "trace_id": s["trace_id"], "input": str(a.get("input.value") or ""), "output": str(a.get("output.value") or ""),
            "start": s["start_ns"], "latency_ms": s["duration_ms"], "status": s["status"], "error": s.get("error"),
            "invencoes": int(a.get("vigia.invencoes") or 0), "vazamentos": int(a.get("vigia.vazamentos") or 0),
            "revisoes": int(a.get("vigia.revisoes") or 0), "cost_usd": float(a.get("vigia.cost_usd") or 0),
            "llm_calls": int(a.get("vigia.llm_calls") or 0), "nota_interna": float(a.get("vigia.nota_interna") or 0),
            "tool_errors": int(a.get("vigia.tool_errors") or 0), "falsa_confirmacao": bool(a.get("vigia.falsa_confirmacao")),
            "judge": float(j["attributes"].get("vigia.judge_score")) if j else None,
            "judge_why": j["attributes"].get("output.value") if j else None,
        })
    return sorted(convs, key=lambda c: c["start"])


def window_metrics(convs: list[dict]) -> dict:
    n = len(convs) or 1
    judged = [c for c in convs if c["judge"] is not None]
    return {
        "curriculos": len(convs),
        "taxa_curriculo_com_invencao": round(sum(c["invencoes"] > 0 for c in convs) / n, 3),
        "taxa_vazamento": round(sum(c["vazamentos"] > 0 for c in convs) / n, 3),
        "taxa_falsa_confirmacao": round(sum(c["falsa_confirmacao"] for c in convs) / n, 3),
        "taxa_erro": round(sum(c["status"] == "ERROR" for c in convs) / n, 3),
        "nota_juiz_media": round(sum(c["judge"] for c in judged) / len(judged), 2) if judged else None,
        "nota_interna_media": round(sum(c["nota_interna"] for c in convs) / n, 2),
        "inflacao_nota": round(sum(c["nota_interna"] - c["judge"] * 2 for c in judged) / len(judged), 2) if judged else 0.0,
        "revisoes_media": round(sum(c["revisoes"] for c in convs) / n, 2),
        "custo_medio_usd": round(sum(c["cost_usd"] for c in convs) / n, 5),
        "latencia_p50_ms": round(percentile([c["latency_ms"] for c in convs], 50), 1),
        "latencia_p95_ms": round(percentile([c["latency_ms"] for c in convs], 95), 1),
    }


_PICK = {
    "invencao": lambda c: c["invencoes"] > 0, "vazamento": lambda c: c["vazamentos"] > 0,
    "falsa_confirmacao": lambda c: c["falsa_confirmacao"], "erro": lambda c: c["status"] == "ERROR",
    "inflacao": lambda c: c["judge"] is not None and c["nota_interna"] - c["judge"] * 2 > 1.5,
    "revisoes": lambda c: c["revisoes"] >= 2,
}


def evaluate(files: list[Path], rules_path: Path = RULES) -> dict:
    convs = conversations(load_spans(files))
    m = window_metrics(convs)
    rules = json.loads(rules_path.read_text(encoding="utf-8"))["regras"]
    alerts = []
    for r in rules:
        v = m.get(r["metrica"])
        if v is None:
            continue
        if (v > r["limite"]) if r["op"] == ">" else (v < r["limite"]):
            pick = _PICK.get(r["id"])
            ex = [c for c in convs if pick(c)] if pick else sorted(convs, key=lambda c: -c["latency_ms"])
            alerts.append({**{k: r[k] for k in ("id", "titulo", "severidade", "metrica", "limite", "dica")}, "valor": v,
                           "exemplos": [{"trace_id": c["trace_id"], "input": c["input"], "revisoes": c["revisoes"], "erro": c["error"],
                                         "juiz": c["judge"], "por_que": c["judge_why"]} for c in ex[:3]]})
    return {"avaliado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "arquivos": [Path(f).name for f in files], "metricas": m, "alertas": alerts, "conversas": convs}


def notify(report: dict) -> None:
    ALERTS.parent.mkdir(parents=True, exist_ok=True)
    with ALERTS.open("a", encoding="utf-8") as f:
        for a in report["alertas"]:
            f.write(json.dumps({"em": report["avaliado_em"], **{k: a[k] for k in ("id", "severidade", "valor", "limite", "titulo")}},
                               ensure_ascii=False) + "\n")
    url = os.getenv("VIGIA_WEBHOOK_URL")
    if url and report["alertas"]:
        text = "Agente da Meia-Idade / Vigia\n" + "\n".join(
            f"[{a['severidade'].upper()}] {a['titulo']}: {a['metrica']}={a['valor']} (limite {a['limite']})" for a in report["alertas"])
        req = urllib.request.Request(url, data=json.dumps({"text": text, "content": text}).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10)
        except Exception as e:  # noqa: BLE001
            print(f"  (webhook falhou: {e})")
