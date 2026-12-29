"""OpenTelemetry tracing for agent runs, written to a JSONL file per run.

Span and attribute names follow the OpenTelemetry GenAI semantic conventions
(invoke_agent, chat, execute_tool; gen_ai.* attributes). Those conventions still have
"Development" status, so names may change: pin the version you build against.

Swap FileSpanExporter for an OTLP exporter to send the same spans to Jaeger,
Grafana Tempo, Langfuse, Phoenix or any other OTLP backend.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Tracer

# Fields that must never reach a trace. Replaced, not dropped, so readers can see
# that something was there.
SENSITIVE_KEYS = {"customer_email", "email", "card_number", "iban"}


def redact(value):
    if isinstance(value, dict):
        return {k: "[REDACTED]" if k in SENSITIVE_KEYS else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def redact_json_text(text: str) -> str:
    try:
        return json.dumps(redact(json.loads(text)))
    except (json.JSONDecodeError, TypeError):
        return text


class FileSpanExporter(SpanExporter):
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("")

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        with self.path.open("a") as f:
            for span in spans:
                f.write(json.dumps(_span_to_dict(span)) + "\n")
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        pass


def _span_to_dict(span: ReadableSpan) -> dict:
    parent = span.parent
    return {
        "name": span.name,
        "trace_id": format(span.context.trace_id, "032x"),
        "span_id": format(span.context.span_id, "016x"),
        "parent_span_id": format(parent.span_id, "016x") if parent else None,
        "start_ns": span.start_time,
        "end_ns": span.end_time,
        "status": span.status.status_code.name,
        "attributes": dict(span.attributes or {}),
    }


def make_tracer(trace_path: Path) -> tuple[Tracer, TracerProvider]:
    """A tracer for one run. Not global, so several runs can share one process."""
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(FileSpanExporter(trace_path)))
    return provider.get_tracer("refund_agent"), provider


def load_spans(trace_path: Path) -> list[dict]:
    return [json.loads(line) for line in trace_path.read_text().splitlines() if line.strip()]


def format_trace(spans: list[dict]) -> str:
    """Render spans as a tree, one line per span, in start order."""
    children: dict[str | None, list[dict]] = {}
    for span in sorted(spans, key=lambda s: s["start_ns"]):
        children.setdefault(span["parent_span_id"], []).append(span)

    lines: list[str] = []

    def walk(parent_id, prefix):
        kids = children.get(parent_id, [])
        if len(kids) > 14:
            # Long loops: show the start and the end, not forty identical lines.
            hidden = len(kids) - 10
            marker = {"name": f"... {hidden} more spans ...", "span_id": None, "attributes": {}, "status": "UNSET"}
            kids = kids[:6] + [marker] + kids[-4:]
        for i, span in enumerate(kids):
            last = i == len(kids) - 1
            branch = "" if parent_id is None else ("└─ " if last else "├─ ")
            lines.append(prefix + branch + _describe(span))
            if span["span_id"] is None:
                continue  # the "... more spans ..." marker has no children
            walk(span["span_id"], prefix + ("" if parent_id is None else ("   " if last else "│  ")))

    walk(None, "")
    return "\n".join(lines)


def _describe(span: dict) -> str:
    a = span["attributes"]
    op = a.get("gen_ai.operation.name")
    if op == "chat":
        detail = f"in={a.get('gen_ai.usage.input_tokens')} out={a.get('gen_ai.usage.output_tokens')}"
    elif op == "execute_tool":
        outcome = "ERROR " + a.get("error.type", "") if span["status"] == "ERROR" else "ok"
        if span["status"] == "ERROR" and a.get("error.type") == "ToolError":
            outcome += f" ({a.get('app.error_message', '')})"
        extras = [f"{k.split('.', 1)[1]}={a[k]}" for k in sorted(a) if k.startswith(("refund.", "approval."))]
        detail = " ".join([outcome, *extras])
    elif op == "invoke_agent":
        detail = (
            f"controls={a.get('app.controls')} steps={a.get('app.steps')} "
            f"cost=${a.get('app.cost_usd', 0):.4f} stop={a.get('app.stop_reason')}"
        )
    else:
        detail = ""
    return f"{span['name']:<40} {detail}".rstrip()
