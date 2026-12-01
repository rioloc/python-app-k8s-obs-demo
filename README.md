# Deploy Python App in Kubernetes — demo repository

Supporting repository for a 30-minute, demo-driven meetup talk. A small FastAPI
order service — backed by PostgreSQL in a separate `storage` namespace,
migrated at Pod startup by an init container — is containerized, deployed to a
local Kubernetes cluster (kind), fully instrumented (metrics, logs, dashboards)
and contains one **intentional connection leak**: every `GET /orders` opens a
new PostgreSQL connection and never closes it. PostgreSQL terminates the
resulting idle sessions itself (`idle_session_timeout`), producing a
self-healing but visibly broken service — until the fix branch closes it.

## Talk structure (branches)

| Branch | Content | Image tag |
|---|---|---|
| `main` | Complete application, Kubernetes infrastructure, observability stack and the intentional connection leak | `carmelor/python-ct-app:main` |
| `fix/connection-leak` | Derived from `main`; only the changes required to fix the leak (psycopg context managers, no pool) | `carmelor/python-ct-app:fix-connection-leak` |

Two branches only. Verify the fix diff with:

```bash
git diff main fix/connection-leak --stat   # only app/main.py + tests
```

## The failure scenario (branch `main`)

- Every `GET /orders` calls `psycopg.connect()` and appends the connection to
  an **unbounded global list**, so it is never closed and never
  garbage-collected. `autocommit=True` keeps the leaked sessions *idle*
  (not idle in transaction).
- PostgreSQL runs with `max_connections=35` and
  `superuser_reserved_connections=3` → **32 usable slots** for the
  non-superuser `appuser` account (the app never connects as superuser).
- `ALTER ROLE appuser SET idle_session_timeout = '10s'` (in
  `migrations/001_init.sql`): PostgreSQL terminates appuser sessions idle for
  more than 10 seconds, releasing their slots.
- The traffic generator drives ~5 req/s. Each request consumes a fresh slot,
  so the 32 slots fill in ~7 s; requests then fail with **HTTP 500**
  (`FATAL: sorry, too many clients already`), until the first leaked sessions
  hit the 10 s idle timeout and free their slots — a sustained **sawtooth of
  intermittent 5xx** with no Pod restarts.
- `manifests/traffic-generator/traffic-generator.yaml` is the single in-cluster Python
  generator (Deployment `traffic-generator`, one Pod per simulated user:
  random think time + a session of sequential requests, all tuned via the
  `traffic-generator-config` ConfigMap). The calm baseline is the same
  Deployment with users thinking 10-15 s (~0.33 req/s) — slower than the
  10 s idle timeout, so leaked sessions are reaped before the next burst and
  **no errors occur**; `make traffic` just switches think time to 0.5-1 s.
- Health probes (`/healthz`, `/readyz`) stay minimal on purpose: all Pods
  remain Running and Ready; the failure surfaces only on business requests,
  where metrics and alerts can see it. `db_connection_errors_total`,
  `db_connections_created_total`, `http_requests_total` and
  `http_request_duration_seconds` are exposed on `/metrics`.
- Actual database sessions and capacity are monitored via the
  **postgres-exporter** (`pg_demo_sessions`, `pg_settings_max_connections`).
  The length of the Python connection list is never used as a connection
  measure.

## Prerequisites

| Tool | Tested version |
|---|---|
| Docker | 29.x |
| kind | v0.31.0 |
| kubectl | v1.35.0 (cluster: Kubernetes v1.34) |
| Helm | v3.17 |
| Git | any recent |
| Python | 3.15 (for local tests) |
| K9s | optional |

Pinned charts: `kube-prometheus-stack 94.2.2`, `loki 7.7.0`, `fluent-bit 0.58.4`,
`prometheus-postgres-exporter 8.3.0` (scrapes the demo PostgreSQL in
namespace `storage`, with custom session metrics).

## Setup from a fresh clone

```bash
git checkout main
make cluster      # kind cluster "python-demo" (1 control-plane, 2 workers)
make monitoring   # kube-prometheus-stack + Loki + Fluent Bit + postgres-exporter
make build        # carmelor/python-ct-app:main (local build)
make push         # push to Docker Hub (optional: images are already public)
make deploy       # namespace + Service + Deployment (3 replicas), waits for readiness
make slow-traffic # in-cluster baseline generator, ~0.33 req/s (no failures)
make traffic      # in-cluster traffic generator, ~5 req/s (triggers the failure)
```

The images are published on Docker Hub (`carmelor/python-ct-app`, one tag per
branch), so `make deploy` pulls them directly — no `kind load` needed. To
(re)publish after changing the code:

```bash
git checkout main && make build && make push
git checkout fix/connection-leak && make build && make push   # tag: fix-connection-leak
```

## Grafana: datasource and dashboard (manual, before the talk)

The Prometheus datasource is provisioned by the kube-prometheus-stack chart
with uid `prometheus`. Add Loki manually:

1. `make grafana` → <http://localhost:3000>
2. Get the admin password: `kubectl get secret -n monitoring kube-prometheus-stack-grafana -o jsonpath='{.data.admin-password}' | base64 -d`
3. Connections → Data sources → Add Loki: URL `http://loki-gateway.monitoring.svc:80`, uid **`loki`** (dashboard panels reference this uid). Add HTTP header `X-Scope-OrgId: demo` — the Loki gateway requires it even with multi-tenancy disabled.
4. Dashboards → New → Import → paste
   `infra/monitoring/grafana/dashboards/python-app.json` (Python Application
   Overview) and `infra/monitoring/grafana/dashboards/postgres.json`
   (PostgreSQL Overview). Or run `make dashboards`.

Demo credentials are chart-generated and local to your laptop; nothing here
is committed or production-relevant.

## Everyday commands

```bash
kubectl get pods -n demo
kubectl rollout status deployment/python-app -n demo
kubectl logs -n demo deploy/traffic-generator --tail 20
kubectl logs -n demo deploy/python-app --tail 50 | grep database_connection_error
make stop-traffic
make stop-slow-traffic
make grafana / make prometheus / make alertmanager        # UI port-forwards
make test                                                 # local pytest
make clean                                                # delete ONLY the python-demo kind cluster
```

The Deployment runs 3 replicas on both branches — the failure comes from the
leak, not from scaling.

## Architecture notes (PostgreSQL)

- PostgreSQL runs in namespace `storage` (`infra/postgres.yaml`), reached
  directly at `postgres.storage.svc.cluster.local:5432` with
  `max_connections=35` and `superuser_reserved_connections=3` (32 usable for
  the app). The app connects as the non-superuser `appuser` account;
  migrations run as the database owner and create `appuser` with the minimum
  required privileges **and** `idle_session_timeout = '10s'` scoped to that
  role.
- SQL migrations live in `migrations/` and are **baked into the app image**.
- An init container runs `python -m app.migrate` (same image as the app)
  **before** the app container starts; the SQL is idempotent, so it is safe
  on every Pod start. Seed data: the original three sample orders plus
  generated ones (ids 1-50).
- `GET /orders` paginates server-side: `?offset=0&limit=20` (limit 1-100).
- Demo credentials (`orders/orders`, `appuser/apppass`) are in the manifests,
  local cluster only.
- `make test` starts a disposable PostgreSQL container, applies migrations
  and runs pytest against it.

## Troubleshooting

- **Pod `ImagePullBackOff`**: check Docker Hub reachability; images are pulled
  from `carmelor/python-ct-app` (public, no pull secret needed).
- **Intermittent 500s on `GET /orders` (branch `main`)**: that is the demo.
  Confirm in PostgreSQL: `kubectl exec -n storage deploy/postgres -- psql -U
  orders -d orders -c "SELECT count(*) FROM pg_stat_activity"` sawtoothing
  around 32, and `FATAL: sorry, too many clients already` in
  `kubectl logs -n demo deploy/python-app`.
- **Dashboard metrics empty**: check Prometheus → Status → Targets shows
  `demo/python-app/...` and `monitoring/postgres-exporter/...` targets.
- **Loki logs missing**: `kubectl logs -n monitoring -l app.kubernetes.io/name=fluent-bit`.
- **Wrong cluster**: all commands target context `kind-python-demo`; check `kubectl config current-context`.

## Cleanup

`make clean` deletes the kind cluster `python-demo` only; it never touches
other clusters. To remove just the app: `kubectl delete namespace demo`.

See [DEMO.md](DEMO.md) for the presenter runbook.
