"""Prometheus 메트릭 정의 + exemplar 첨부 (Metrics → Trace 연결).

prometheus-fastapi-instrumentator의 기본 세트(`metrics.default()`)를 그대로 쓰면
exemplar를 붙일 수 없어서 두 가지를 직접 구현한다.

1. `http_metrics()` — 기본 세트와 동일한 메트릭 이름/라벨/버킷을 유지하면서
   히스토그램 observe와 카운터 inc에 현재 요청의 trace_id를 exemplar로 첨부한다.
   (기존 대시보드/알람 쿼리는 그대로 동작한다)
2. `expose_metrics()` — instrumentator의 `.expose()`는 text/plain 포맷만 내보내는데
   exemplar는 OpenMetrics 포맷에서만 노출되므로, Accept 헤더를 보고 포맷을 고른다.

`http_metrics()`는 instrumentator 미들웨어가 응답을 돌려준 뒤에 호출되지만,
FastAPIInstrumentor가 `build_middleware_stack`을 감싸서 OTel 미들웨어를 항상
사용자 미들웨어 바깥에 두기 때문에 그 시점에도 서버 스팬 컨텍스트가 살아 있다.
즉 `trace.get_current_span()`이 로그와 동일한 trace_id를 돌려준다.
"""

from typing import Dict, Optional

from fastapi import FastAPI
from opentelemetry import trace
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    Counter,
    Histogram,
    Summary,
    generate_latest,
)
from prometheus_client.openmetrics.exposition import (
    CONTENT_TYPE_LATEST as OPENMETRICS_CONTENT_TYPE,
)
from prometheus_client.openmetrics.exposition import (
    generate_latest as openmetrics_generate_latest,
)
from prometheus_fastapi_instrumentator.metrics import Info
from starlette.requests import Request
from starlette.responses import Response

# instrumentator 기본값과 동일한 버킷 (변경 시 기존 히스토그램 쿼리 호환성 깨짐)
_LATENCY_HIGHR_BUCKETS = (
    0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 2.5,
    3, 3.5, 4, 4.5, 5, 7.5, 10, 30, 60, float("inf"),
)
_LATENCY_LOWR_BUCKETS = (0.1, 0.5, 1, float("inf"))

_OPENMETRICS_ACCEPT = "application/openmetrics-text"

REQUESTS_TOTAL = Counter(
    name="http_requests_total",
    documentation="Total number of requests by method, status and handler.",
    labelnames=("method", "status", "handler"),
)

REQUEST_SIZE = Summary(
    name="http_request_size_bytes",
    documentation="Content length of incoming requests by handler.",
    labelnames=("handler",),
)

RESPONSE_SIZE = Summary(
    name="http_response_size_bytes",
    documentation="Content length of outgoing responses by handler.",
    labelnames=("handler",),
)

LATENCY_HIGHR = Histogram(
    name="http_request_duration_highr_seconds",
    documentation="Latency with many buckets but no API specific labels.",
    buckets=_LATENCY_HIGHR_BUCKETS,
)

LATENCY_LOWR = Histogram(
    name="http_request_duration_seconds",
    documentation="Latency with only few buckets by handler.",
    buckets=_LATENCY_LOWR_BUCKETS,
    labelnames=("method", "handler"),
)


def _trace_exemplar() -> Optional[Dict[str, str]]:
    """현재 OTel 컨텍스트의 trace_id를 exemplar 라벨로 반환.

    logging_config._add_trace_context와 동일한 값을 사용하므로
    로그의 trace_id와 exemplar의 trace_id가 정확히 일치한다.
    샘플링되지 않은 트레이스는 Tempo에 없으므로 exemplar를 붙이지 않는다.
    """
    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid or not ctx.trace_flags.sampled:
        return None
    return {"trace_id": format(ctx.trace_id, "032x")}


def http_metrics(info: Info) -> None:
    """instrumentator가 요청마다 호출하는 계측 함수 (기본 세트 + exemplar)."""
    exemplar = _trace_exemplar()
    duration = info.modified_duration

    REQUESTS_TOTAL.labels(
        info.method, info.modified_status, info.modified_handler
    ).inc(exemplar=exemplar)

    REQUEST_SIZE.labels(info.modified_handler).observe(
        int(info.request.headers.get("Content-Length", 0))
    )

    if info.response and hasattr(info.response, "headers"):
        RESPONSE_SIZE.labels(info.modified_handler).observe(
            int(info.response.headers.get("Content-Length", 0))
        )
    else:
        RESPONSE_SIZE.labels(info.modified_handler).observe(0)

    LATENCY_HIGHR.observe(duration, exemplar=exemplar)
    LATENCY_LOWR.labels(
        method=info.method, handler=info.modified_handler
    ).observe(duration, exemplar=exemplar)


def expose_metrics(app: FastAPI, endpoint: str = "/metrics") -> None:
    """/metrics 노출. Accept 헤더가 OpenMetrics면 exemplar를 포함해 응답한다."""

    def metrics(request: Request) -> Response:
        if _OPENMETRICS_ACCEPT in request.headers.get("Accept", ""):
            return Response(
                content=openmetrics_generate_latest(REGISTRY),
                media_type=OPENMETRICS_CONTENT_TYPE,
            )
        return Response(content=generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)

    app.get(endpoint)(metrics)
