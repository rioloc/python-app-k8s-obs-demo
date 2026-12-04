# Deploy Python App in Kubernetes — demo repository

Supporting repository for a 30-minute, demo-driven meetup talk. A small FastAPI
order service — backed by PostgreSQL in a separate `storage` namespace,
migrated at Pod startup by an init container — is containerized, deployed to a
local Kubernetes cluster (kind), fully instrumented (metrics, logs, dashboards)
and contains one **intentional connection leak**: every `GET /orders` opens a
new PostgreSQL connection and never closes it. PostgreSQL terminates the
resulting idle sessions itself (`idle_session_timeout`), producing a
self-healing but visibly broken service — until the fix branch closes it.

This document covers everything: repo overview, failure scenario, setup,
everyday commands, troubleshooting, cleanup **and the presenter runbook**
(section at the end).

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
- Under fast traffic each request consumes a fresh slot: the 32 slots fill
  quickly; requests then fail with **HTTP 500**
  (`FATAL: sorry, too many clients already`), until the first leaked sessions
  hit the 10 s idle timeout and free their slots — a sustained **sawtooth of
  intermittent 5xx** with no Pod restarts.
- Health probes (`/healthz`, `/readyz`) stay minimal on purpose: all Pods
  remain Running and Ready; the failure surfaces only on business requests,
  where metrics and alerts can see it. `db_connection_errors_total`,
  `db_connections_created_total`, `http_requests_total` and
  `http_request_duration_seconds` are exposed on `/metrics`.
- Actual database sessions and capacity are monitored via the
  **postgres-exporter** (`pg_demo_sessions`, `pg_settings_max_connections`).
  The length of the Python connection list is never used as a connection
  measure.

## Traffic generator and traffic modes

`manifests/traffic-generator/traffic-generator.yaml` is the single in-cluster
Python generator (Deployment `traffic-generator`, one Pod per simulated user:
random think time + a session of sequential requests, all tuned via the
`traffic-generator-config` ConfigMap: `THINK_MIN`/`THINK_MAX`, user count =
Deployment replicas). The Makefile targets patch the ConfigMap and scale the
Deployment:

| Make target | Users | Think time | Effect |
|---|---:|---|---|
| `make slow-traffic` | 2 | 10–15 s (~0.33 req/s) | Calm baseline: leaked sessions are reaped by the 10 s idle timeout before the user comes back — **no errors** |
| `make traffic` | 4 | 10–15 s (~0.66 req/s) | Medium traffic, 2× slow — **still no failures** |
| `make high-traffic` | 2 | 0.5–1 s | Fast users: the 32 usable slots fill quickly and `idle_session_timeout` reclaims them in a sawtooth → **moderate intermittent 500s** |
| `make stop-traffic` | — | — | Stop the generator (alias `stop-slow-traffic`) |

Saturation math: each fast user leaks ~3 connections every ~2.5 s
(think ~0.75 s + a session of 3 GETs with pauses) ≈ 1.2–1.6 conn/s per user.
At steady state roughly `rate × 10 s` connections are open (before
`idle_session_timeout` reaps them), so the 32 usable slots saturate when the
leak rate passes ~3.2 conn/s — that is **2–3 or more fast users**. With
`make high-traffic` the connection count pins right at the cap: a fraction of
requests fails with 500, the rest still succeed — intermittent, realistic
errors, no wall of red, no Pod restarts.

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
make high-traffic # fast traffic (triggers the failure)
```

The images are published on Docker Hub (`carmelor/python-ct-app`, one tag per
branch), so `make deploy` pulls them directly — no `kind load` needed. To
(re)publish after changing the code:

```bash
git checkout main && make build && make push
git checkout fix/connection-leak && make build && make push   # tag: fix-connection-leak
```

## Grafana: datasource and dashboards

The Prometheus datasource is provisioned by the kube-prometheus-stack chart
with uid `prometheus`. Add Loki manually (or via `make dashboards`, which
uploads both the datasource and the dashboards through the Grafana API and
assumes `make grafana` is running on :3000):

1. `make grafana` → <http://localhost:3000>
2. Get the admin password: `kubectl get secret -n monitoring kube-prometheus-stack-grafana -o jsonpath='{.data.admin-password}' | base64 -d`
3. Connections → Data sources → Add Loki: URL `http://loki-gateway.monitoring.svc:80`, uid **`loki`** (dashboard panels reference this uid). Add HTTP header `X-Scope-OrgId: demo` — the Loki gateway requires it even with multi-tenancy disabled.
4. Dashboards → New → Import → paste
   `infra/monitoring/grafana/dashboards/python-app.json` (**Python Application
   Overview**: request rate, 5xx rate, latency p95, replicas, requests per Pod,
   DB connections created per second per Pod, database connection errors,
   PostgreSQL sessions by state) and
   `infra/monitoring/grafana/dashboards/postgres.json` (**PostgreSQL
   Overview**: pg up, database size, sessions total/idle/active, max
   connections, connection utilization %, transactions and rows rates). Or run
   `make dashboards`.

Demo credentials are chart-generated and local to your laptop; nothing here
is committed or production-relevant.

## Everyday commands

```bash
kubectl get pods -n demo
kubectl rollout status deployment/python-app -n demo
kubectl logs -n demo deploy/traffic-generator --tail 20
kubectl logs -n demo deploy/python-app --tail 50 | grep database_connection_error
make stop-traffic
make grafana / make prometheus / make alertmanager        # UI port-forwards
make rollback                                             # rollout undo to the previous revision
make verify-branch                                        # fix branch differs from main only by the leak fix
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
other clusters. To remove just the app: `make clean-app` (deletes the `demo`
and `storage` namespaces, keeps monitoring).

---

# Runbook

Everything above the line is done **before** the talk (cluster, monitoring,
Grafana datasource, imported dashboards, image built). At demo start,
namespace `demo` and `storage` must not exist:

```bash
make clean-app    # deletes demo + storage, keeps monitoring (before the talk, if rehearsing)
```

All live steps run on branch `main`.

## 1. Deploy the application (~8 min)

```bash
git checkout main
cat Dockerfile                      # walk through: slim image, non-root, 1 worker
cat app/main.py                     # walk through the leak: psycopg.connect() +
                                    # LEAKED_CONNECTIONS.append(conn), never closed
kubectl apply -f infra/postgres.yaml
kubectl rollout status deployment/postgres -n storage
kubectl apply -f manifests/namespace.yaml
kubectl apply -f manifests/service.yaml -f manifests/deployment.yaml
kubectl rollout status deployment/python-app -n demo    # 3 replicas
kubectl get pods -n demo -o wide
make slow-traffic                                     # calm baseline: 2 slow users, no errors
kubectl port-forward -n demo svc/python-app 8000:8000 &
curl localhost:8000/metrics                            # raw Prometheus exposition
```

Point out the PostgreSQL settings while it deploys:

```bash
kubectl exec -n storage deploy/postgres -- psql -U orders -d orders \
  -c "SHOW max_connections; SHOW superuser_reserved_connections;"
kubectl exec -n storage deploy/postgres -- psql -U orders -d orders \
  -c "SELECT rolname, rolconfig FROM pg_roles WHERE rolname='appuser'"
# appuser | {idle_session_timeout=10s}  <- scoped to the app role only
```

## 2. Watch the failure (~7 min)

Start from the calm baseline (`make slow-traffic`): 2 simulated users in
slow mode (think 10-15 s), each making a session of 3 requests — slower
than the 10 s idle timeout, so leaked sessions are reaped before the user
comes back. Everything looks healthy (a few sessions, no errors).

Optionally step up with `make traffic` (4 users, still slow think time —
more traffic, **still no errors**: the leak stays hidden because
`idle_session_timeout` keeps up).

Kick off the failure with `make high-traffic`: 2 fast users
(think 0.5-1 s; each GET still opens one new PostgreSQL connection):

```bash
make high-traffic
```

Saturation math: each fast user leaks ~3 connections every ~2.5 s
(think ~0.75 s + a session of 3 GETs with pauses) ≈ 1.2-1.6 conn/s per
user. At steady state roughly `rate x 10 s` connections are open (before
idle_session_timeout reaps them), so the 32 usable slots saturate when the
leak rate passes ~3.2 conn/s — that is **2-3 or more fast users**. With the
fast users the connection count pins right at the cap: a fraction of requests
fails with 500, the rest still succeed — intermittent, realistic errors,
no wall of red. PostgreSQL starts
rejecting connections; 10 s later `idle_session_timeout` reclaims the first
leaked sessions and requests succeed again — a sustained sawtooth.

```bash
kubectl run curl -n demo --rm -i --restart=Never --image=curlimages/curl:8.11.1 -- \
  sh -c 'for i in $(seq 1 20); do curl -s -o /dev/null -w "%{http_code} " http://python-app.demo.svc.cluster.local:8000/orders; done; echo'
# a mix of 200 and 500 — intermittent failures, no Pod restarts

kubectl get pods -n demo     # all Running and Ready the whole time
```

Confirm on the database (the money shot):

```bash
kubectl exec -n storage deploy/postgres -- psql -U orders -d orders \
  -c "SELECT count(*) AS sessions, count(*) FILTER (WHERE state='idle') AS idle FROM pg_stat_activity"
# sawtoothing around 32 sessions, almost all idle (autocommit), of max 35
```

In Grafana:

- **Python Application Overview**: *HTTP 5xx error rate (%)* spikes
  intermittently and `PythonAppHighErrorRate` fires; *DB connections created
  (per second, per Pod)* keeps climbing — one per request; *Database
  connection errors (per second)* counts the `too many clients` failures;
  *PostgreSQL sessions by state* shows the leaked sessions are **idle**.
- **PostgreSQL Overview**: *Connection utilization (%)* sawtooths against the
  35-connection cap; *Sessions: total / idle / active* confirms the same.

Diagnose in Loki (`Explore`):

```logql
{namespace="demo", app="python-app"} | json | level = "error"
```

→ structured `database_connection_error` events containing
`FATAL: sorry, too many clients already`.

## 3. Fix and recover (~5 min)

The fix branch changes only `app/main.py` (and its test): no global list,
no pool — a psycopg context manager closes the connection after each request.

```bash
git checkout fix/connection-leak
git diff main -- app/main.py           # the context-manager fix
make build                             # carmelor/python-ct-app:fix-connection-leak
make push
make deploy
kubectl rollout status deployment/python-app -n demo
```

After the rollout (same 3 replicas, same traffic, same PostgreSQL):

```bash
kubectl exec -n storage deploy/postgres -- psql -U orders -d orders \
  -c "SELECT count(*) FROM pg_stat_activity"      # back to ~1-2 sessions
kubectl run curl -n demo --rm -i --restart=Never --image=curlimages/curl:8.11.1 -- \
  sh -c 'for i in $(seq 1 20); do curl -s -o /dev/null -w "%{http_code} " http://python-app.demo.svc.cluster.local:8000/orders; done; echo'
# 200 200 200 ... no 500s
```

In Grafana: connection utilization drops to near zero, the 5xx rate
disappears and the alert resolves once the 1m rate window drains (~60-90s)
plus `for: 30s`. Takeaway: the leak was invisible without metrics and logs —
connection exhaustion surfaces only as unexplained user-facing errors.

Fallback: `make rollback` restores the previous (leaky) revision if you want
to re-show the failure; in a real GitOps workflow the declarative source must
be reconciled instead.
