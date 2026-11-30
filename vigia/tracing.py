"""Observabilidade: OpenTelemetry + OpenInference.

Cada passo do Agente da Meia-Idade (crew, tarefas, agentes, ferramentas) vira um span OpenTelemetry
pelo instrumentador oficial do CrewAI da OpenInference. As chamadas ao modelo ganham um span LLM com
modelo e tokens, para qualquer provedor (inclusive o simulado).
Os spans vão para até três destinos ao mesmo tempo:

1. memória: o avaliador lê os spans da conversa que acabou de rodar;
2. arquivo JSONL em data/traces/: o monitor e o dashboard leem daqui (sem servidor);
3. OTLP, opcional: Arize Phoenix (http://localhost:6006/v1/traces) ou Langfuse,
   para navegar pelos traces numa interface pronta.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Sequence

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

KEEP_ATTRS = (
    "openinference.span.kind", "llm.model_name", "llm.token_count.prompt", "llm.token_count.completion",
    "llm.token_count.total", "tool.name", "session.id", "langgraph_node", "metadata",
)
TEXT_ATTRS = ("input.value", "output.value")

_state: dict = {}


def _span_dict(span: ReadableSpan) -> dict:
    attrs = dict(span.attributes or {})
    out = {k: v for k, v in attrs.items() if k in KEEP_ATTRS or k.startswith("vigia.")}
    for k in TEXT_ATTRS:
        if k in attrs:
            out[k] = str(attrs[k])[:600]
    ctx = span.get_span_context()
    return {
        "trace_id": format(ctx.trace_id, "032x"),
        "span_id": format(ctx.span_id, "016x"),
        "parent_id": format(span.parent.span_id, "016x") if span.parent else None,
        "name": span.name,
        "start_ns": span.start_time,
        "end_ns": span.end_time,
        "duration_ms": round((span.end_time - span.start_time) / 1e6, 2),
        "status": span.status.status_code.name,
        "error": next((e.attributes.get("exception.message") for e in span.events if e.name == "exception"), None)
        or (span.status.description or None),
        "attributes": out,
    }


class JsonlSpanExporter(SpanExporter):
    """Grava cada span como uma linha JSON (formato simples, legível e versionável)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            for s in spans:
                f.write(json.dumps(_span_dict(s), ensure_ascii=False, default=str) + "\n")
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:  # noqa: D401
        return None


def setup(jsonl_path: Path | None = None, otlp_endpoint: str | None = None, service: str = "meu-emprego-novo") -> trace.Tracer:
    """Configura o OpenTelemetry uma única vez por processo."""
    if _state.get("provider"):
        if jsonl_path:
            set_jsonl(jsonl_path)
        return _state["tracer"]

    provider = TracerProvider(resource=Resource.create({"service.name": service, "service.version": "vigia-1.0"}))
    memory = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    _state.update(provider=provider, memory=memory, jsonl=None)
    if jsonl_path:
        set_jsonl(jsonl_path)

    endpoint = otlp_endpoint or os.getenv("VIGIA_OTLP_ENDPOINT")
    if endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        headers = {}
        if os.getenv("VIGIA_OTLP_HEADERS"):  # ex.: Langfuse "Authorization=Basic xxx"
            headers = dict(h.split("=", 1) for h in os.environ["VIGIA_OTLP_HEADERS"].split(","))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, headers=headers)))
        _state["otlp"] = endpoint

    from openinference.instrumentation.crewai import CrewAIInstrumentor

    CrewAIInstrumentor().instrument(tracer_provider=provider)
    _state["tracer"] = provider.get_tracer("vigia")
    _instrument_llm_calls(_state["tracer"])
    return _state["tracer"]


def _subclasses(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from _subclasses(sub)


def _instrument_llm_calls(tracer) -> None:
    """Um span LLM por chamada ao modelo, com tokens medidos pelo próprio CrewAI (delta do contador)."""
    from crewai.llms.base_llm import BaseLLM

    import crewai.llm  # noqa: F401  (registra a classe LLM padrão)
    try:
        import crewai.llms.providers  # noqa: F401
    except Exception:  # noqa: BLE001
        pass
    from vigia import simulated_llm  # noqa: F401

    for cls in [BaseLLM, *_subclasses(BaseLLM)]:
        fn = cls.__dict__.get("call")
        if not fn or getattr(fn, "_vigia", False):
            continue

        def wrapped(self, messages, *a, _fn=fn, **k):
            before = dict(getattr(self, "_token_usage", {}) or {})
            with tracer.start_as_current_span(f"llm {getattr(self, 'model', '')}") as sp:
                sp.set_attribute("openinference.span.kind", "LLM")
                sp.set_attribute("llm.model_name", str(getattr(self, "model", "")))
                msgs = messages if isinstance(messages, list) else [{"content": messages}]
                sp.set_attribute("input.value", str(msgs[-1].get("content", ""))[-1500:] if msgs else "")
                out = _fn(self, messages, *a, **k)
                after = getattr(self, "_token_usage", {}) or {}
                pin = after.get("prompt_tokens", 0) - before.get("prompt_tokens", 0)
                pout = after.get("completion_tokens", 0) - before.get("completion_tokens", 0)
                sp.set_attribute("llm.token_count.prompt", int(pin))
                sp.set_attribute("llm.token_count.completion", int(pout))
                sp.set_attribute("output.value", str(out)[:1500])
                return out

        wrapped._vigia = True
        setattr(cls, "call", wrapped)

    from crewai.tools.structured_tool import CrewStructuredTool

    if not getattr(CrewStructuredTool.invoke, "_vigia", False):
        original = CrewStructuredTool.invoke

        def invoke(self, input, *a, _fn=original, **k):  # noqa: A002
            with tracer.start_as_current_span(self.name) as sp:
                sp.set_attribute("openinference.span.kind", "TOOL")
                sp.set_attribute("tool.name", self.name)
                sp.set_attribute("input.value", json.dumps(input, ensure_ascii=False, default=str)[:1500])
                try:
                    out = _fn(self, input, *a, **k)
                except Exception as e:  # noqa: BLE001
                    sp.record_exception(e)
                    from opentelemetry.trace import Status, StatusCode

                    sp.set_status(Status(StatusCode.ERROR, str(e)[:200]))
                    raise
                sp.set_attribute("output.value", str(out)[:1500])
                if str(out).startswith("Error"):
                    from opentelemetry.trace import Status, StatusCode

                    sp.set_status(Status(StatusCode.ERROR, str(out)[:200]))
                return out

        invoke._vigia = True
        CrewStructuredTool.invoke = invoke


class _SwitchableJsonl(SpanExporter):
    def export(self, spans):
        exp = _state.get("jsonl")
        return exp.export(spans) if exp else SpanExportResult.SUCCESS

    def shutdown(self):
        return None


def set_jsonl(path: Path) -> None:
    """Troca o arquivo de destino (um arquivo por rodada)."""
    if not _state.get("jsonl_processor"):
        proc = SimpleSpanProcessor(_SwitchableJsonl())
        _state["provider"].add_span_processor(proc)
        _state["jsonl_processor"] = proc
    _state["jsonl"] = JsonlSpanExporter(path)


def spans_for_trace(trace_id: int) -> list[dict]:
    """Spans (já finalizados) de um trace, em formato dict, ordenados pelo início."""
    memory: InMemorySpanExporter = _state["memory"]
    found = [s for s in memory.get_finished_spans() if s.get_span_context().trace_id == trace_id]
    return sorted((_span_dict(s) for s in found), key=lambda d: d["start_ns"])


def clear_memory() -> None:
    _state["memory"].clear()


def flush() -> None:
    if _state.get("provider"):
        _state["provider"].force_flush()


def otlp_endpoint() -> str | None:
    return _state.get("otlp")
