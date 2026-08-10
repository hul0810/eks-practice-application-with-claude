from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from prometheus_fastapi_instrumentator import Instrumentator
from .config import settings
from .telemetry import init_telemetry
from .logging_config import configure_logging
from .middleware import CorrelationIdMiddleware, AccessLogMiddleware
from .metrics import http_metrics, expose_metrics
from .routes import health, products, orders

configure_logging(settings.service_name, settings.release_version)

app = FastAPI(
    title=settings.service_name,
    version=settings.release_version,
    docs_url="/docs",
)

init_telemetry(app, settings.service_name, settings.release_version, settings.otlp_endpoint)

app.add_middleware(AccessLogMiddleware)
app.add_middleware(CorrelationIdMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=1000)

# 기본 메트릭 세트 대신 exemplar를 붙이는 http_metrics를 사용하고,
# expose()도 OpenMetrics 협상을 하는 expose_metrics로 교체한다 (app/metrics.py 참고)
Instrumentator(
    should_group_status_codes=False,
    excluded_handlers=["/health", "/ready", "/metrics"],
).add(http_metrics).instrument(app)

expose_metrics(app, endpoint="/metrics")

app.include_router(health.router, tags=["probe"])
app.include_router(products.router, prefix="/api/v1/products", tags=["products"])
app.include_router(orders.router, prefix="/api/v1/orders", tags=["orders"])
