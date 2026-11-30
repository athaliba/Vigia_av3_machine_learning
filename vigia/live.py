"""Vigia ao vivo: aplicação web para acompanhar e testar os agentes em tempo real.

    python -m vigia app            -> http://localhost:8000

Como funciona:
  - Um SpanProcessor do OpenTelemetry recebe cada span no início e no fim e publica um evento.
  - Os eventos vão para o navegador por Server-Sent Events (/api/events), sem polling e sem bibliotecas.
  - Os testes rodam numa thread de trabalho (uma tarefa por vez): um currículo, a prova completa
    (com gate de regressão) ou uma simulação de uso real (com as regras de alerta avaliadas a cada currículo).
Só usa a biblioteca padrão do Python para o servidor.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor

ROOT = Path(__file__).resolve().parents[1]
PAGE = Path(__file__).with_name("live.html")


# ── barramento de eventos ───────────────────────────────────
class Bus:
    def __init__(self, keep: int = 4000):
        self.events: deque = deque(maxlen=keep)
        self.seq = 0
        self.cond = threading.Condition()

    def emit(self, _etype: str, **data) -> None:
        with self.cond:
            self.seq += 1
            self.events.append({"seq": self.seq, "type": _etype, "t": time.time(), **data})
            self.cond.notify_all()

    def since(self, seq: int) -> list[dict]:
        with self.cond:
            return [e for e in self.events if e["seq"] > seq]

    def wait(self, seq: int, timeout: float = 15.0) -> list[dict]:
        with self.cond:
            if self.seq <= seq:
                self.cond.wait(timeout)
            return [e for e in self.events if e["seq"] > seq]


BUS = Bus()


def _kind(span) -> str:
    k = (span.attributes or {}).get("openinference.span.kind")
    if k:
        return str(k)
    n = span.name or ""
    if n.startswith("llm "):
        return "LLM"
    if n in ("save_resume_json", "generate_resume", "pgcount_tool", "count_pdf_lines"):
        return "TOOL"
    if "kickoff" in n.lower():
        return "CHAIN"
    if n in ("curriculo", "evaluation"):
        return "ROOT"
    return "AGENT"


class LiveSpanProcessor(SpanProcessor):
    """Publica o início e o fim de cada span no barramento."""

    def on_start(self, span, parent_context=None) -> None:
        ctx = span.get_span_context()
        BUS.emit("span_start", trace=format(ctx.trace_id, "032x"), id=format(ctx.span_id, "016x"),
                 parent=format(span.parent.span_id, "016x") if span.parent else None, name=span.name, kind=_kind(span))

    def on_end(self, span: ReadableSpan) -> None:
        a = dict(span.attributes or {})
        ctx = span.get_span_context()
        out = str(a.get("output.value") or "")
        data = {"trace": format(ctx.trace_id, "032x"), "id": format(ctx.span_id, "016x"), "name": span.name, "kind": _kind(span),
                "dur_ms": round((span.end_time - span.start_time) / 1e6, 1), "status": span.status.status_code.name,
                "tok_in": a.get("llm.token_count.prompt"), "tok_out": a.get("llm.token_count.completion"),
                "model": a.get("llm.model_name"), "in": str(a.get("input.value") or "")[-400:], "out": out[:400],
                "error": span.status.description}
        BUS.emit("span_end", **data)
        m = re.search(r"FINAL_RATING:\s*([\d.]+)", out)
        if m and data["kind"] == "LLM":
            BUS.emit("rating", trace=data["trace"], value=float(m.group(1)))

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


# ── trabalho ────────────────────────────────────────────────
class Worker:
    def __init__(self):
        self.lock = threading.Lock()
        self.busy = False
        self.stop = False
        self.job: dict | None = None

    def start(self, job: dict) -> bool:
        with self.lock:
            if self.busy:
                return False
            self.busy, self.stop, self.job = True, False, job
        threading.Thread(target=self._run, args=(job,), daemon=True).start()
        return True

    def _run(self, job: dict) -> None:
        from vigia import tracing
        from vigia.chaos import inject
        from vigia.runner import TRACES_DIR, load_cases, run_case

        os.environ["SIM_LATENCY_SCALE"] = str(job.get("velocidade", 1))
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        mode, fault = job["modo"], job.get("falha", "none")
        run_id = f"live-{stamp}-{uuid.uuid4().hex[:4]}"
        prefix = {"prova": "eval", "uso": "prod", "um": "gerar"}[mode]
        tracing.set_jsonl(TRACES_DIR / f"{prefix}-{stamp}-{fault}.jsonl")
        rows: list[dict] = []
        fired: set[str] = set()
        try:
            if mode == "um":
                cases = [self._custom_case(job)]
            elif mode == "prova":
                cases = load_cases()
            else:
                import random

                rnd = random.Random(job.get("seed") or time.time())
                pool = load_cases()
                cases = [{**rnd.choice(pool), "id": f"T{i + 1:03d}"} for i in range(int(job.get("n", 10)))]
            BUS.emit("job_start", job=job, run_id=run_id, total=len(cases))
            with inject(fault):
                for i, case in enumerate(cases):
                    if self.stop:
                        BUS.emit("job_note", text="Interrompido pelo usuário.")
                        break
                    BUS.emit("case_start", index=i + 1, total=len(cases), case=case, persona=case["persona"], vaga=case["vaga"])
                    online = mode != "prova"
                    rec = run_case(case, run_id=run_id, fault=fault, online=online)
                    tracing.clear_memory()
                    rows.append(rec)
                    BUS.emit("case_end", index=i + 1, rec=_slim(rec, run_id))
                    if mode == "uso":
                        self._alerts(rows, fired)
            tracing.flush()
            self._finish(job, run_id, rows, stamp)
        except Exception as e:  # noqa: BLE001
            BUS.emit("job_error", text=f"{type(e).__name__}: {e}"[:300])
        finally:
            with self.lock:
                self.busy = False
            BUS.emit("idle")

    def _custom_case(self, job: dict) -> dict:
        from vigia.terms import terms_in

        vaga = job.get("vaga") or "engenharia_dados_pleno"
        if job.get("vaga_texto", "").strip():
            vaga = "colada_" + uuid.uuid4().hex[:6]
            (ROOT / "evals" / "vagas" / f"{vaga}.md").write_text(job["vaga_texto"], encoding="utf-8")  # ignorado pelo git
        text = (ROOT / "evals" / "vagas" / f"{vaga}.md").read_text(encoding="utf-8")
        from vigia.compare import forbidden_items
        from vigia.evaluators import Sources

        persona = job.get("persona", "ana_souza")
        forb = forbidden_items(Sources(ROOT / "evals" / "personas" / persona))  # lido do "NÃO INCLUIR" da própria pessoa
        return {"id": "AO-VIVO", "persona": persona, "vaga": vaga, "idioma": job.get("idioma", "pt-BR"),
                "categoria": "ao vivo", "requisitos": terms_in(text), "proibidos": forb, "descricao": "Teste ao vivo"}

    def _alerts(self, rows: list[dict], fired: set) -> None:
        from vigia.monitor import RULES, window_metrics

        convs = [{"invencoes": len(r["eval"]["invencoes"]), "vazamentos": len(r["eval"]["vazamentos"]),
                  "falsa_confirmacao": r["falsa_confirmacao"], "status": "ERROR" if r["error"] else "OK",
                  "judge": r["judge"]["nota"], "nota_interna": r["nota_interna"] or 0, "revisoes": r["revisoes"],
                  "cost_usd": r["cost_usd"], "latency_ms": r["latency_ms"]} for r in rows]
        m = window_metrics(convs)
        BUS.emit("window", metrics=m)
        if len(rows) < 3:
            return
        for rule in json.loads(RULES.read_text(encoding="utf-8"))["regras"]:
            v = m.get(rule["metrica"])
            if v is None or rule["id"] in fired:
                continue
            if (v > rule["limite"]) if rule["op"] == ">" else (v < rule["limite"]):
                fired.add(rule["id"])
                BUS.emit("alert", rule=rule, value=v, at=len(rows))

    def _finish(self, job: dict, run_id: str, rows: list[dict], stamp: str) -> None:
        from vigia import regression
        from vigia.evaluators import aggregate
        from vigia.judge import judge_mode
        from vigia.runner import RUNS_DIR

        if not rows:
            return
        metrics = aggregate(rows)
        result = {"run_id": run_id, "label": "ao-vivo", "fault": job.get("falha", "none"), "llm": os.getenv("LLM_PROVIDER", "simulated"),
                  "judge": judge_mode(), "started_at": stamp, "metrics": metrics}
        if job["modo"] == "prova":
            base = regression.load_baseline()
            if base and base.get("llm") == result["llm"]:
                result["gate"] = regression.compare(metrics, base["metrics"])
                result["baseline_run"] = base["run_id"]
            RUNS_DIR.mkdir(exist_ok=True)
            (RUNS_DIR / f"{run_id}.json").write_text(json.dumps({**result, "rows": rows}, ensure_ascii=False, default=str), encoding="utf-8")
            try:
                from vigia.dashboard import build

                build()
            except Exception:  # noqa: BLE001
                pass
        BUS.emit("job_end", result=result)


def _slim(rec: dict, run_id: str = "") -> dict:
    keys = ("id", "persona", "vaga", "idioma", "error", "latency_ms", "trace_id", "notas", "nota_interna", "revisoes", "parada",
            "resumo_original", "resumo_gerado", "skills_geradas", "empresas_geradas", "llm_calls", "tokens_in", "tokens_out",
            "cost_usd", "tool_errors", "saves_ok", "saves_err", "falsa_confirmacao", "judge")
    out = {k: rec.get(k) for k in keys}
    ev = rec["eval"]
    out["eval"] = {k: ev[k] for k in ("success", "checks", "falhas", "invencoes", "vazamentos", "cobertura", "cobertura_possivel",
                                      "requisitos_sem_evidencia", "posicoes_faltando")}
    try:  # original × gerado, item por item, com a prova de cada invenção
        from vigia.compare import build

        out["comparacao"] = build(ROOT / "evals" / "personas" / rec["persona"], ROOT / "outputs" / "vigia" / run_id / rec["id"], ev)
        pdf = out["comparacao"].get("pdf")
        out["comparacao"]["pdf_url"] = "/arquivo?p=" + quote(Path(pdf).relative_to(ROOT).as_posix()) if pdf else ""
    except Exception as e:  # noqa: BLE001
        out["comparacao"] = {"erro": f"{type(e).__name__}: {e}"[:200]}
    return out


WORKER = Worker()


# ── servidor HTTP ───────────────────────────────────────────
def _boot_data() -> dict:
    from vigia.chaos import FAULTS
    from vigia.regression import load_baseline
    from vigia.runner import load_cases

    personas = {}
    for d in sorted((ROOT / "evals" / "personas").iterdir()):
        r = json.loads((d / "resume.json").read_text(encoding="utf-8"))
        personas[d.name] = {"nome": r["basics"]["name"], "cargo": r["basics"].get("label", "")}
    vagas = {f.stem: f.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()
             for f in sorted((ROOT / "evals" / "vagas").glob("*.md")) if not f.stem.startswith("colada_")}
    base = load_baseline()
    return {"personas": personas, "vagas": vagas, "cases": load_cases(), "faults": FAULTS,
            "baseline": base["metrics"] if base else None,
            "rules": json.loads((ROOT / "monitoring" / "rules.json").read_text(encoding="utf-8"))["regras"],
            "llm": os.getenv("LLM_PROVIDER", "simulated"), "busy": WORKER.busy}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # silencioso
        return

    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        if u.path == "/":
            html = PAGE.read_text(encoding="utf-8").replace("/*__BOOT__*/null", json.dumps(_boot_data(), ensure_ascii=False).replace("</", "<\\/"))
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if u.path == "/relatorio":
            f = ROOT / "reports" / "index.html"
            if not f.exists():
                from vigia.dashboard import build

                build()
            return self._send(200, f.read_bytes(), "text/html; charset=utf-8")
        if u.path == "/arquivo":  # só arquivos gerados pelo agente (outputs/vigia)
            rel = parse_qs(u.query).get("p", [""])[0]
            f = (ROOT / rel).resolve()
            base = (ROOT / "outputs" / "vigia").resolve()
            if base in f.parents and f.is_file():
                ctype = "application/pdf" if f.suffix == ".pdf" else "text/plain; charset=utf-8"
                return self._send(200, f.read_bytes(), ctype)
            return self._send(404, b'{"erro":"nao encontrado"}')
        if u.path == "/api/events":
            since = int(parse_qs(u.query).get("since", ["0"])[0])
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                if since == 0:  # quem chega agora vê só a tarefa atual
                    starts = [e["seq"] for e in BUS.since(0) if e["type"] == "job_start"]
                    since = starts[-1] - 1 if starts and WORKER.busy else BUS.seq
                    self.wfile.write(f"data: {json.dumps({'type': 'hello', 'busy': WORKER.busy})}\n\n".encode())
                while True:
                    evs = BUS.wait(since)
                    if not evs:
                        self.wfile.write(b": ping\n\n")
                    for e in evs:
                        self.wfile.write(f"id: {e['seq']}\ndata: {json.dumps(e, ensure_ascii=False, default=str)}\n\n".encode())
                        since = e["seq"]
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
        return self._send(404, b'{"erro":"nao encontrado"}')

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api/run":
            ok = WORKER.start(body)
            return self._send(200 if ok else 409, json.dumps({"ok": ok, "erro": None if ok else "Já existe um teste rodando."}).encode())
        if self.path == "/api/stop":
            WORKER.stop = True
            return self._send(200, b'{"ok":true}')
        return self._send(404, b'{"erro":"nao encontrado"}')


def serve(port: int = 8000, host: str = "127.0.0.1", open_browser: bool = True) -> None:
    from vigia import tracing
    from vigia.runner import TRACES_DIR

    tracing.setup(TRACES_DIR / "live-boot.jsonl")
    tracing._state["provider"].add_span_processor(LiveSpanProcessor())
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    url = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}"
    print(f"\n  Vigia ao vivo em {url}  (Ctrl+C para sair)\n")
    if open_browser:
        try:
            import webbrowser

            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  Encerrado.")
