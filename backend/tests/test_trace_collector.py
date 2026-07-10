import json

from app.services.trace import TraceCollector, TraceContext


def test_trace_collector_keeps_ids_and_finishes_error_span(caplog) -> None:
    context = TraceContext(request_id="req_1", operation="test.operation")

    with caplog.at_level("INFO", logger="app.trace"):
        with TraceCollector(context) as trace:
            span = trace.start_span("unit.work", paper_id="paper_1")
            trace.finish_span(span, status="error", error_type="ValueError")

    records = [
        json.loads(record.message)
        for record in caplog.records
        if record.name == "app.trace"
    ]
    assert {record["trace_id"] for record in records} == {context.trace_id}
    assert {record["request_id"] for record in records} == {"req_1"}
    finished = [
        record for record in records if record["event"] == "span_finish"
    ][0]
    assert finished["metadata"]["operation"] == "unit.work"
    assert finished["metadata"]["status"] == "error"
    assert finished["metadata"]["error_type"] == "ValueError"
