# Agent prompt — Deploy Python App in Kubernetes

## Mission

Implement a complete, reproducible Git repository for a 30-minute technical meetup talk titled **Deploy Python App in Kubernetes**. The talk is developer-oriented, mostly live demonstration, with minimal slides. All repository documentation, source comments and identifiers should be in English.

Build the repository, not just a proposal or a collection of snippets. Work in the current repository, inspect existing files first, preserve unrelated work, and do not push to a remote unless explicitly authorized. Create real Git commits and branches if the environment permits; report any limitation instead of claiming success.

## 1. Git history and branches — two-branch strategy

The original three-branch plan (`01-basic` → `02-observability` → `03-failure`) was replaced by a **two-branch strategy** that is easier to demo and rehearse:

```text
main
  └── fix/connection-leak
```

- `main`: complete application (PostgreSQL-backed FastAPI order service), Kubernetes infrastructure, full observability stack, and one **intentional connection leak** in `GET /orders`. Image tag `carmelor/python-ct-app:main`.
- `fix/connection-leak`: branched from the final commit of `main`; contains **only the changes required to fix the leak** (psycopg context managers, no pool, no registry). Image tag `carmelor/python-ct-app:fix-connection-leak`.

Keep Kubernetes Deployment, Service, labels and namespace identical across the branches; only `app/main.py` (+ tests) differ. The fix diff must be tiny and explainable in one screen:

```bash
git diff main fix/connection-leak --stat   # only app/main.py + tests
```

Document the rollback path (`kubectl rollout undo` / redeploy of `main`) and that declarative source must be reconciled in a real GitOps workflow.

## 2. Repository layout

```text
.
├── app/
│   ├── main.py                # FastAPI app, DB access, the leak (main) / the fix (fix branch)
│   ├── logging_config.py      # structlog JSON logging to stdout
│   ├── metrics.py             # prometheus_client setup
│   ├── migrate.py             # schema migration, run by the deployment init container
│   └── traffic_generator.py   # in-cluster traffic client (one Pod per simulated user)
├── infra/
│   ├── kind/cluster.yaml
│   ├── postgres.yaml          # PostgreSQL in namespace `storage`
│   └── monitoring/
│       ├── prometheus-stack-values.yaml
│       ├── loki-values.yaml
│       ├── fluent-bit-values.yaml
│       ├── postgres-exporter values (or equivalent)
│       └── grafana/dashboards/
│           ├── python-app.json
│           └── postgres.json
├── manifests/
│   ├── namespace.yaml
│   ├── deployment.yaml
│   ├── service.yaml
│   ├── servicemonitor.yaml
│   ├── prometheusrule.yaml
│   └── traffic-generator/
│       ├── traffic-generator.yaml   # fast mode (~5 req/s, triggers the leak)
│       └── slowtraffic.yaml         # baseline mode (~0.33 req/s, own Deployment name, no slot exhaustion)
├── migrations/001_init.sql
├── scripts/traffic.sh
├── Dockerfile
├── requirements.txt
├── Makefile
├── README.md
└── DEMO.md
```

## 3. Application and database — branch `main`

- Small FastAPI order service **backed by PostgreSQL** (separate `storage` namespace), schema migrated at Pod startup by an init container (`migrations/001_init.sql`). Endpoints: `GET /`, `GET /orders`, `POST /orders`, `GET /healthz`, `GET /readyz`.
- **The intentional bug is a connection leak**: every `GET /orders` calls `psycopg.connect()` and appends the connection to an unbounded global list; connections are never closed and never garbage-collected. `autocommit=True` keeps leaked sessions *idle* (not idle in transaction).
- PostgreSQL capacity math is deliberate and must be kept exact:
  - `max_connections=35`, `superuser_reserved_connections=3` → **32 usable slots** for `appuser` (the app never connects as superuser).
  - `ALTER ROLE appuser SET idle_session_timeout = '10s'` (role-scoped, set in the migration): PostgreSQL terminates appuser sessions idle more than 10 s, releasing their slots.
- With fast traffic (~5 req/s) each request consumes a fresh slot: 32 slots fill in ~7 s, then requests fail with **HTTP 500** (`FATAL: sorry, too many clients already`) until `idle_session_timeout` reaps the first leaked sessions — a sustained **sawtooth of intermittent 5xx** with no Pod restarts and both probes green.
- **Traffic generator**: one in-cluster Python Deployment, one Pod per simulated user (random think time + a session of sequential requests, all tuned via the `traffic-generator-config` ConfigMap).
  - `slowtraffic.yaml` is the calm baseline: 2 users thinking 10–15 s (~0.33 req/s), **own Deployment name** so switching modes never exhausts slots or races the previous generator. Slower than the 10 s idle timeout → leaked sessions are reaped before the next request → **no errors**.
  - `make traffic` switches the same generator to fast mode (4 users, think 0.5–1 s ≈ 3.2+ conn/s leak rate) to saturate the 32 slots.
- Saturation math to keep documented: each fast user leaks ~3 connections every ~2.5 s ≈ 1.2–1.6 conn/s per user; steady-state open connections ≈ `rate × 10 s`; saturation at ~3.2 conn/s, i.e. **2–3 or more fast users**. With 4 users the count pins at the cap: a fraction of requests 500s, the rest succeed — intermittent, realistic errors, no wall of red.
- Health probes stay minimal on purpose: Pods remain Running and Ready; the failure surfaces only on business requests where metrics and alerts can see it.

## 4. Branch `fix/connection-leak`

- Fix the leak the idiomatic way: `with psycopg.connect(...) as conn:` context managers — no pool, no registry, no `finally: conn.close()` boilerplate. Keep the diff minimal (a few lines in `app/main.py` plus tests).
- Existing instrumentation (branch-`main` metrics, logs, dashboards) must show recovery without any new observability code: sessions drop to a small steady number, 5xx rate returns to zero, alert resolves after its windows.

## 5. Monitoring infrastructure — present on both branches

Install into namespace `monitoring` using pinned Helm charts:

1. `prometheus-community/kube-prometheus-stack` (Prometheus Operator, Prometheus, Alertmanager, Grafana, kube-state-metrics, node exporter).
2. Grafana Loki, single-binary, replication factor one, local storage; authentication/tenant handling consistent with Fluent Bit and Grafana.
3. Fluent Bit as a DaemonSet: node file collection, CRI parsing, Kubernetes metadata enrichment, native Loki output. Low-cardinality labels only (`namespace`, `app`, optionally `pod`); no request/order IDs as labels. Filter to demo logs where useful.
4. **postgres-exporter**: database sessions and capacity come from `pg_demo_sessions` and `pg_settings_max_connections`. The length of the Python leaked-connection list is **never** used as a connection measure on dashboards.

Prometheus Operator selectors must discover the `ServiceMonitor`/`PrometheusRule` in namespace `demo`; scrape individual Pod endpoints; short scrape/evaluation intervals for the demo (postgres-exporter scraped at 1 s). Alertmanager must actually receive the firing alert; no external notifications required.

Application metrics on `/metrics`: `db_connection_errors_total`, `db_connections_created_total`, `http_requests_total`, `http_request_duration_seconds`. Structured JSON logs (structlog) must include enough context (event, level, timestamp, request ID, method/route, status, duration, hostname) to diagnose the leak from Loki alone; exclude secrets.

### Grafana and dashboards

- Two dashboard JSONs: `python-app.json` (request rate, 5xx ratio, latency p95, replicas, requests per Pod, Loki error logs) and `postgres.json` (sessions: total via `increase`-based counters, and `sum by (state)` for session states — plain `idle` is the leak signature; **no idle-in-transaction line**, the leak is plain idle).
- Dashboards are uploaded via the Grafana HTTP API (`make dashboards`), not a provisioning sidecar; the Loki datasource is added the same way (also documented as a manual step). Use stable datasource UIDs. Manual import before the talk is the fallback.
- Handle idle/zero traffic without misleading values; short default time range and refresh for a projector.

## 6. Makefile and documentation

```text
make cluster        # create the named kind cluster
make monitoring     # install pinned Helm charts, wait for readiness
make build          # build the branch-specific image tag
make load           # load image into kind
make deploy         # apply storage + demo manifests in correct order, wait for rollout
make slow-traffic   # calm baseline generator (~0.33 req/s, no errors)
make traffic        # fast traffic generator (saturates PG slots, sawtooth 5xx)
make stop-traffic   # stop generators safely
make dashboards     # upload dashboards + Loki datasource to the Grafana API
make clean-app      # delete demo + storage namespaces, keep monitoring
make test           # local tests
```

- Scripts fail clearly on errors; destructive cleanup is explicit and scoped to the named demo cluster only; no committed secrets.
- `README.md`: prerequisites, version compatibility, fresh-clone setup, branch structure, failure-scenario explanation (slot math, idle timeout, sawtooth), slow-traffic baseline, troubleshooting, cleanup, prebuild/preload fallback.
- `DEMO.md`: presenter runbook with exact commands in order, expected results, and the baseline-then-fail narrative: deploy → calm baseline looks healthy → `make traffic` → saturation → sawtooth → psql `pg_stat_activity` money shot → fix branch rollout → recovery. Cluster, monitoring, datasources and dashboards ready before the talk; `demo` and `storage` namespaces absent at demo start.

## 7. Live presentation sequence (30 minutes)

| Section | Time | Demonstration |
|---|---:|---|
| Introduction | 1 min | Slides |
| Containerization & Kubernetes Deployment | ~8 min | Dockerfile, app code, postgres, manifests, rollout, scaling, calm baseline traffic |
| Application Observability | ~6 min | Structured logs in Loki, `/metrics`, ServiceMonitor, Grafana, postgres-exporter sessions |
| Troubleshooting & Recovery | ~10 min | `make traffic` → intermittent 500s → alert → psql diagnosis → `fix/connection-leak` rollout → recovery, alert resolves |
| Key Takeaways | 1 min | Slides |
| Buffer | ~4 min | Demo delays |

## 8. Acceptance criteria and validation

- Two real branches with correct ancestry; infrastructure files identical across them; fix diff limited to `app/main.py` + tests.
- `main` under slow traffic: no errors, healthy dashboards, few PG sessions. Under fast traffic: sawtooth of intermittent 5xx, all Pods Running and Ready, `pg_stat_activity` shows ~32 sessions mostly idle, alert fires in Alertmanager.
- `fix/connection-leak`: sessions drop to a small steady number, error rate returns to zero, alert resolves after the configured windows; `kubectl rollout undo` restores the leaky version as a fallback demo path.
- Dashboard JSONs valid and importable/uploadable; no custom dashboard sidecar.
- All chart versions and configurations pinned; fresh setup instructions accurate; unit tests for the leak/fix behaviour pass (`make test`).
- Run available tests and, if Docker/kind are available, the end-to-end sequence. Do not claim a live test passed if it could not be run. Record failures, limitations and exact reproduction commands.

## 9. Final agent response

Return a concise implementation summary, branch names and commit SHAs, repository structure, setup commands, live demo commands, test results and any remaining blockers. Keep the repository on `main` as the demo start branch. Do not create slides: this task is the complete demo repository only.
