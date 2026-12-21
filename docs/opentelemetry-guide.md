# 📊 OpenTelemetry & Observability Guide

This guide explains how to monitor, trace, and scrape metrics across the **py-phone-caller** microservices stack. For turnkey Grafana dashboard provisioning and APISIX/Keycloak gateway telemetry, also see **[`deploy/docs/07-enterprise-gateway-and-observability.md`](../deploy/docs/07-enterprise-gateway-and-observability.md)** and **[`deploy/dashboards/`](../deploy/dashboards/README.md)**.

---

## 📑 Table of Contents

1. [Observability Architecture Overview](#1-observability-architecture-overview)
2. [Standardized Health, Liveness & Readiness Probes](#2-standardized-health-liveness--readiness-probes)
3. [Prometheus Metrics Scraping (`/metrics`)](#3-prometheus-metrics-scraping-metrics)
4. [Distributed Tracing with OpenTelemetry (OTel)](#4-distributed-tracing-with-opentelemetry-otel)
5. [Starting a Local Jaeger or Grafana Tempo Collector](#5-starting-a-local-jaeger-or-grafana-tempo-collector)
6. [Automatic Code Instrumentation](#6-automatic-code-instrumentation)

---

## 1. Observability Architecture Overview

**py-phone-caller** provides a dual-mode observability architecture:
1. **Pull-based Metrics & Health/Readiness Probes**: Every HTTP microservice exposes standardized `/health`, `/healthz`, `/live`, dependency-aware `/ready`, and Prometheus `/metrics` endpoints.
2. **Push-based Distributed Tracing**: When enabled, services push OpenTelemetry (OTel) spans over OTLP gRPC to a centralized trace collector (Jaeger or Grafana Tempo).

```text
[ Prometheus / Scrapers ] <--- HTTP GET /metrics, /health & /ready --- [ All py-phone-caller Microservices ]
                                                                               |
[ Grafana Tempo / Jaeger ] <--- OTLP gRPC (Port 4317) -------------------------+
```

---

## 2. Standardized Health, Liveness & Readiness Probes

Every HTTP microservice automatically registers uniform JSON liveness endpoints via `py_phone_caller_utils.telemetry`, alongside dependency-aware readiness probes (`ReadinessRegistry`):

- **Liveness**: `GET /health`, `GET /healthz`, `GET /live` (HTTP `200 OK` when the process is alive).
- **Readiness**: `GET /ready` (HTTP `200 OK` when downstream dependencies such as PostgreSQL pools, Redis broker, or Asterisk ARI/PJSIP trunk are ready; HTTP `503 Service Unavailable` when degraded).

### Liveness Response Payload Schema:
```json
{
  "status": "healthy",
  "service": "asterisk_caller",
  "version": "1.2.1"
}
```

These endpoints are used by Docker `HEALTHCHECK` directives, Kubernetes `livenessProbe`/`readinessProbe` manifests (`deploy/k8s/` & `deploy/helm/`), `verify_deployment.py`, [Day-2 SRE Runbook & Watchdog](sre-day2-operations-and-watchdog.md), [Services & Endpoints Reference](services-and-endpoints.md), and the [12-Gate End-to-End Validation Checklist](../deploy/docs/10-end-to-end-installation-validation.md).

---

## 3. Prometheus Metrics Scraping (`/metrics`)

Each HTTP microservice exposes Prometheus metrics on its primary port:

| Microservice | Port | Metric URL | Liveness / Readiness URLs |
| :--- | :---: | :--- | :--- |
| **`py_phone_caller_ui`** | `5000` | `http://<host>:5000/metrics` | `/health`, `/live`, `/ready` |
| **`asterisk_caller`** | `8081` | `http://<host>:8081/metrics` | `/health`, `/ready` (Asterisk ARI & PJSIP) |
| **`generate_audio`** | `8082` | `http://<host>:8082/metrics` | `/health`, `/ready`, `/languages` |
| **`caller_register`** | `8083` | `http://<host>:8083/metrics` | `/health`, `/ready` (PostgreSQL pool) |
| **`caller_prometheus_webhook`** | `8084` | `http://<host>:8084/metrics` | `/health`, `/live`, `/ready` |
| **`caller_sms`** | `8085` | `http://<host>:8085/metrics` | `/health`, `/ready` (PostgreSQL pool) |
| **`caller_scheduler`** | `8086` | `http://<host>:8086/metrics` | `/health`, `/ready` (Redis broker) |
| **`caller_address_book`** | `8087` | `http://<host>:8087/metrics` | `/health`, `/ready` (PostgreSQL pool) |
| **`openalertd`** *(optional)* | `8090` | `http://<host>:8090/metrics` | `/health`, `/api/v1/status` |

### Prometheus Scrape Configuration (`prometheus.yml`):
```yaml
scrape_configs:
  - job_name: 'py-phone-caller'
    scrape_interval: 15s
    static_configs:
      - targets:
          - '127.0.0.1:5000'
          - '127.0.0.1:8081'
          - '127.0.0.1:8082'
          - '127.0.0.1:8083'
          - '127.0.0.1:8084'
          - '127.0.0.1:8085'
          - '127.0.0.1:8086'
          - '127.0.0.1:8087'
```

---

## 4. Distributed Tracing with OpenTelemetry (OTel)

When enabled, requests crossing service boundaries (e.g. from UI ➔ Scheduler ➔ Caller ➔ PBX) propagate W3C trace context headers, generating a unified distributed trace.

### Configuration

#### Via Environment Variables (Recommended):
```bash
export ENABLE_TELEMETRY=true
export OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4317
export OTEL_SERVICE_NAME=py-phone-caller
```

#### Via `settings.toml`:
```toml
[telemetry]
enabled = true
endpoint = "http://jaeger:4317"
```

---

## 5. Starting a Local Jaeger or Grafana Tempo Collector

### Option A: Jaeger All-In-One (Lightweight)
Run Jaeger in Docker or Podman:
```bash
docker run -d --name jaeger \
  -p 16686:16686 \
  -p 4317:4317 \
  -e COLLECTOR_OTLP_ENABLED=true \
  jaegertracing/all-in-one:latest
```
- **Web UI**: Open `http://localhost:16686` to inspect traces.

### Option B: Grafana + Tempo Stack
For detailed TraceQL query capabilities, see the [Grafana Tempo Traces Guide](tempo_traces.md).

---

## 6. Automatic Code Instrumentation

The shared telemetry module (`py_phone_caller_utils.telemetry`) automatically instruments:
- **`aiohttp`** (Asynchronous HTTP server & client sessions)
- **`Flask`** (Web UI endpoints and request lifecycle)
- **`AsyncPG` & `Piccolo`** (PostgreSQL database queries and execution time)
- **`Celery`** (Task enqueueing, latency, and background worker execution)
- **`Requests`** (Synchronous external HTTP calls)
- **Process Metrics** (CPU utilization, virtual memory RSS, Python GC collections)

No manual span code is required in business logic; all incoming and outgoing calls are traced out of the box.
