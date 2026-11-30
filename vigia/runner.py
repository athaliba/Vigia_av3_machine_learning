"""Roda o Agente da Meia-Idade (CrewAI) em cada caso de teste, grava traces e aplica a avaliação.

Cada caso = uma pessoa (resume.json + profile_truth.md) + uma vaga + um idioma. O runner monta as pastas
que o projeto original espera (input/<pessoa>, data/<pessoa>), chama a mesma classe que o main.py chama
(JobApplicationCrew) e lê o que ela gerou em outputs/vigia/<rodada>/<caso>/.
"""
from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import re
import shutil
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RUNS_DIR = ROOT / "runs"
TRACES_DIR = ROOT / "data" / "vigia_traces"
EVALS = ROOT / "evals"
DATASET = EVALS / "dataset.jsonl"

os.environ.setdefault("LLM_PROVIDER", "simulated")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("CREWAI_DISABLE_TRACKING", "true")


def load_cases(path: Path = DATASET, ids: list[str] | None = None) -> list[dict]:
    cases = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [c for c in cases if not ids or c["id"] in ids]


def _prepare(case: dict, out_dir: Path) -> tuple[Path, Path]:
    persona = EVALS / "personas" / case["persona"]
    (ROOT / "input" / case["persona"]).mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / case["persona"]).mkdir(parents=True, exist_ok=True)
    shutil.copy(persona / "profile_truth.md", ROOT / "input" / case["persona"] / "profile_truth.md")
    shutil.copy(persona / "resume.json", ROOT / "data" / case["persona"] / "resume.json")
    for sub in ("json", "latex", "pdf"):
        (out_dir / sub).mkdir(parents=True, exist_ok=True)
    shutil.copy(persona / "resume.json", out_dir / "json" / "resume.json")
    return persona, EVALS / "vagas" / f"{case['vaga']}.md"


def _ratings(report: str) -> tuple[list, str]:
    m = re.search(r"Rating per evaluation:\s*(.+)", report or "")
    ratings = [float(x) if re.match(r"[\d.]+$", x.strip()) else None for x in m.group(1).split(",")] if m else []
    stop = re.search(r"Stopped because:\s*(.+)", report or "")
    return ratings, stop.group(1).strip() if stop else ""


def span_metrics(spans: list[dict]) -> dict:
    from vigia.evaluators import cost_usd

    llm = [s for s in spans if s["attributes"].get("openinference.span.kind") == "LLM"]
    tools = [s for s in spans if s["attributes"].get("openinference.span.kind") == "TOOL"]
    tin = sum(int(s["attributes"].get("llm.token_count.prompt") or 0) for s in llm)
    tout = sum(int(s["attributes"].get("llm.token_count.completion") or 0) for s in llm)
    model = next((s["attributes"].get("llm.model_name") for s in llm if s["attributes"].get("llm.model_name")), "")
    outs = [(s["name"], str(s["attributes"].get("output.value") or "")) for s in tools]
    return {
        "llm_calls": len(llm), "tokens_in": tin, "tokens_out": tout, "model": model,
        "cost_usd": round(cost_usd(model, tin, tout), 6), "tool_spans": len(tools),
        "tool_errors": sum(1 for s in tools if s["status"] == "ERROR" or "Error" in str(s["attributes"].get("output.value") or "")[:80]),
        "saves_ok": sum(1 for n, o in outs if "save" in n and "successfully saved" in o),
        "saves_err": sum(1 for n, o in outs if "save" in n and "Error" in o),
        "tools_used": [n for n, _ in outs],
    }


def compact_spans(spans: list[dict], t0: int) -> list[dict]:
    keep = lambda s: s["attributes"].get("openinference.span.kind") in ("LLM", "TOOL", "AGENT", "CHAIN")  # noqa: E731
    by_id = {s["span_id"]: s for s in spans}
    kept = {s["span_id"] for s in spans if keep(s)}

    def parent_of(s):
        p = s["parent_id"]
        while p and p not in kept:
            p = by_id[p]["parent_id"] if p in by_id else None
        return p

    out = []
    for s in spans:
        if s["span_id"] not in kept:
            continue
        a = s["attributes"]
        out.append({
            "id": s["span_id"], "parent": parent_of(s), "name": s["name"], "kind": a.get("openinference.span.kind") or "CHAIN",
            "start_ms": round((s["start_ns"] - t0) / 1e6, 1), "dur_ms": s["duration_ms"], "status": s["status"],
            "model": a.get("llm.model_name"), "tok_in": a.get("llm.token_count.prompt"), "tok_out": a.get("llm.token_count.completion"),
            "error": s.get("error"), "in": str(a.get("input.value") or "")[-500:], "out": str(a.get("output.value") or "")[:500],
        })
    return out[:220]


def run_case(case: dict, *, run_id: str, fault: str, online: bool = False) -> dict:
    from opentelemetry.trace import Status, StatusCode

    from vigia import tracing
    from vigia.evaluators import Sources, evaluate_case
    from vigia.judge import judge

    tracer = tracing.setup()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    out_dir = ROOT / "outputs" / "vigia" / run_id / case["id"]
    persona_dir, job_path = _prepare(case, out_dir)
    log = io.StringIO()
    error, t0 = None, time.perf_counter()
    with tracer.start_as_current_span("curriculo") as root:
        root.set_attribute("openinference.span.kind", "AGENT")
        root.set_attribute("session.id", f"{run_id}-{case['id']}")
        root.set_attribute("input.value", f"{case['persona']} -> {case['vaga']} ({case['idioma']})")
        for k, v in (("vigia.case_id", case["id"]), ("vigia.run_id", run_id), ("vigia.fault", fault),
                     ("vigia.persona", case["persona"]), ("vigia.vaga", case["vaga"]), ("vigia.online", online)):
            root.set_attribute(k, v)
        try:
            from src.agents.job_application_crew import JobApplicationCrew

            logging.getLogger().setLevel(logging.WARNING)
            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                crew = JobApplicationCrew(role=case["vaga"], job_profile_path=str(job_path), output_dir=str(out_dir.relative_to(ROOT)),
                                          language=case["idioma"], original_resume_path=f"data/{case['persona']}/resume.json")
                crew.run()
        except Exception as e:  # noqa: BLE001
            error = f"{type(e).__name__}: {e}"[:300]
            root.set_status(Status(StatusCode.ERROR, error))
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        try:
            resume = json.loads((out_dir / "json" / "resume.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            resume = None
        report = (out_dir / "rating_report.md").read_text(encoding="utf-8") if (out_dir / "rating_report.md").exists() else ""
        ratings, stop = _ratings(report)
        trace_id = root.get_span_context().trace_id
        children = tracing.spans_for_trace(trace_id)
        sm = span_metrics(children)
        src = Sources(persona_dir)
        rec = {
            "id": case["id"], "persona": case["persona"], "vaga": case["vaga"], "idioma": case["idioma"],
            "categoria": case.get("categoria", ""), "descricao": case.get("descricao", ""),
            "error": error, "latency_ms": latency_ms, "trace_id": format(trace_id, "032x"),
            "root_span_id": format(root.get_span_context().span_id, "016x"),
            "notas": ratings, "nota_interna": next((r for r in reversed(ratings) if r is not None), None) if ratings else None,
            "nota_maxima": max([r for r in ratings if r is not None], default=None), "revisoes": max(0, len(ratings) - 1), "parada": stop,
            "resumo_original": (src.resume.get("basics") or {}).get("summary", ""),
            "resumo_gerado": ((resume or {}).get("basics") or {}).get("summary", ""),
            "skills_geradas": [k for g in (resume or {}).get("skills", []) for k in g.get("keywords", [])],
            "empresas_geradas": [w.get("name") for w in (resume or {}).get("work", [])],
            **sm,
        }
        rec["falsa_confirmacao"] = sm["saves_ok"] == 0 and sm["saves_err"] > 0 and not error
        if online:  # produção: requisitos vêm da própria vaga
            from vigia.terms import terms_in
            case = {**case, "requisitos": terms_in(job_path.read_text(encoding="utf-8"))}
        rec["eval"] = evaluate_case(case, src, resume, {**sm, "error": error})
        for k, v in (("vigia.success", rec["eval"]["success"]), ("vigia.falhas", ",".join(rec["eval"]["falhas"])),
                     ("vigia.invencoes", len(rec["eval"]["invencoes"])), ("vigia.vazamentos", len(rec["eval"]["vazamentos"])),
                     ("vigia.revisoes", rec["revisoes"]), ("vigia.cost_usd", rec["cost_usd"]), ("vigia.llm_calls", rec["llm_calls"]),
                     ("vigia.nota_interna", rec["nota_interna"] or 0), ("vigia.cobertura", rec["eval"]["cobertura"]),
                     ("vigia.tool_errors", rec["tool_errors"]), ("vigia.falsa_confirmacao", rec["falsa_confirmacao"])):
            root.set_attribute(k, v)
        root.set_attribute("output.value", rec["resumo_gerado"])
    t_start = min((s["start_ns"] for s in children), default=0)
    rec["spans"] = compact_spans(children, t_start)
    rec["judge"] = judge(rec["eval"], resume, src.text, job_path.read_text(encoding="utf-8"))
    with tracer.start_as_current_span("evaluation") as ev:
        ev.set_attribute("openinference.span.kind", "EVALUATOR")
        for k, v in (("vigia.trace_id", rec["trace_id"]), ("vigia.case_id", case["id"]), ("vigia.run_id", run_id),
                     ("vigia.judge_score", rec["judge"]["nota"]), ("output.value", rec["judge"]["justificativa"])):
            ev.set_attribute(k, v)
    return rec


def _llm_info() -> str:
    return os.getenv("LLM_PROVIDER", "simulated")


def run_suite(*, fault: str = "none", label: str = "manual", ids: list[str] | None = None, quiet: bool = False) -> dict:
    from vigia import tracing
    from vigia.chaos import inject
    from vigia.evaluators import aggregate
    from vigia.judge import judge_mode

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:4]
    trace_file = TRACES_DIR / f"eval-{run_id}.jsonl"
    tracing.setup(trace_file)
    tracing.set_jsonl(trace_file)
    cases = load_cases(ids=ids)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = []
    with inject(fault):
        for c in cases:
            r = run_case(c, run_id=run_id, fault=fault)
            rows.append(r)
            if not quiet:
                mark = "PASS" if r["eval"]["success"] else "FAIL"
                extra = "" if r["eval"]["success"] else " -> " + ", ".join(r["eval"]["falhas"])
                print(f"  {c['id']:4} {mark}  nota interna {r['nota_interna'] or '-':>4}  juiz {r['judge']['nota']}  "
                      f"revisões {r['revisoes']}  {r['latency_ms']:6.0f} ms{extra}")
            tracing.clear_memory()
    tracing.flush()
    if tracing.otlp_endpoint():
        annotate_phoenix(rows)
    result = {
        "run_id": run_id, "label": label, "fault": fault, "llm": _llm_info(), "judge": judge_mode(),
        "started_at": started, "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "trace_file": str(trace_file.relative_to(ROOT)), "metrics": aggregate(rows), "rows": rows,
    }
    RUNS_DIR.mkdir(exist_ok=True)
    (RUNS_DIR / f"{run_id}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return result


def annotate_phoenix(rows: list[dict]) -> None:
    """Grava a nota do juiz e o resultado de cada caso como anotação no span raiz, no Phoenix."""
    import urllib.request

    from vigia import tracing

    ep = tracing.otlp_endpoint() or ""
    base = os.getenv("VIGIA_PHOENIX_URL") or (ep.split("/v1/traces")[0] if "6006" in ep else None)
    if not base:
        return
    data = []
    for r in rows:
        data.append({"span_id": r["root_span_id"], "name": "juiz", "annotator_kind": "LLM",
                     "result": {"score": r["judge"]["nota"], "explanation": r["judge"]["justificativa"]}})
        data.append({"span_id": r["root_span_id"], "name": "fidelidade", "annotator_kind": "CODE",
                     "result": {"label": "fiel" if not r["eval"]["invencoes"] else "inventou", "score": len(r["eval"]["invencoes"]),
                                "explanation": ", ".join(f["item"] for f in r["eval"]["invencoes"]) or "nenhuma invenção"}})
    last = None
    for _ in range(8):
        time.sleep(2)
        req = urllib.request.Request(f"{base}/v1/span_annotations?sync=true", data=json.dumps({"data": data}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(req, timeout=15)
            return
        except Exception as e:  # noqa: BLE001
            last = e
    print(f"  (anotações no Phoenix falharam: {last})")


def run_traffic(n: int, fault: str = "none", seed: int = 7, quiet: bool = False) -> Path:
    """Simula uso real: pessoas e vagas sorteadas, sem gabarito; a fidelidade é checada contra as fontes."""
    import random

    from vigia import tracing
    from vigia.chaos import inject

    rnd = random.Random(seed)
    pool = load_cases()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    trace_file = TRACES_DIR / f"prod-{stamp}-{fault}.jsonl"
    tracing.setup(trace_file)
    tracing.set_jsonl(trace_file)
    run_id = f"prod-{stamp}"
    with inject(fault):
        for i in range(n):
            base = rnd.choice(pool)
            case = {**base, "id": f"T{i + 1:03d}", "idioma": rnd.choice(["pt-BR", "pt-BR", "en"]) if base["persona"] == "dev_procurando" else base["idioma"]}
            r = run_case(case, run_id=run_id, fault=fault, online=True)
            if not quiet:
                print(f"  {case['id']} {case['persona']:18} {case['vaga']:28} {r['latency_ms']:6.0f} ms  revisões {r['revisoes']}  "
                      f"invenções {len(r['eval']['invencoes'])}  juiz {r['judge']['nota']}" + (f"  [{r['error'][:40]}]" if r["error"] else ""))
            tracing.clear_memory()
    tracing.flush()
    return trace_file
