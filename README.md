# Deploy Python App in Kubernetes — demo repository

Supporting repository for a 30-minute, demo-driven meetup talk. A small FastAPI
order service — backed by PostgreSQL in a separate `storage` namespace,
migrated at Pod startup by a sidecar — is containerized, deployed to a local
Kubernetes cluster (kind), instrumented for observability, and then broken on
purpose to demonstrate alerting, diagnosis and rollback.

## Talk structure (branches)

| Branch | Content | Image tag |
|---|---|---|
| `01-basic` | Containerization, Kubernetes Deployment/Service, kind, full monitoring stack (no app instrumentation yet). Latent bug: the connection registry holds up to 7 connections per Pod | `carmelor/python-ct-app:01-basic` |
| `02-observability` | structlog JSON logs, Prometheus metrics (registry state, acquire latency/timeouts, DB errors), ServiceMonitor, PrometheusRule. Scaling to 5 replicas exhausts the 32 usable connections: the 5th Pod degrades — requests queue and time out with 503 while the other Pods keep serving | `carmelor/python-ct-app:02-observability` |
| `03-fix` | Fix: reuse idle connections before creating new ones, and cap the registry at 6 connections per Pod (5 x 6 = 30 fits the 32 usable slots) | `carmelor/python-ct-app:03-fix` |

Branches are cumulative: `01-basic` → `02-observability` → `03-fix`.
Verify with:

```bash
git merge-base --is-ancestor 01-basic 02-observability && echo ok
git merge-base --is-ancestor 02-observability 03-fix && echo ok
git diff 01-basic 02-observability -- app/ manifests/   # the observability diff
git diff 02-observability 03-fix -- app/ manifests/   # the fix diff (registry + Deployment)
git diff 01-basic 02-observability -- infra/monitoring/grafana/dashboards/python-app.json  # dashboard panels added on 02
```

Note: the Grafana dashboard JSON (`infra/monitoring/grafana/dashboards/python-app.json`)
already exists on `01-basic` and references metric names (`http_requests_total`,
`http_request_duration_seconds_bucket`) that are only introduced on
`02-observability`. On branch 01 the metrics panels will show no data — that is
expected and intentional, so the dashboard does not need to change later.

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
namespace `storage`).

## Setup from a fresh clone

```bash
git checkout 01-basic
make cluster      # kind cluster "python-demo" (1 control-plane, 2 workers)
make monitoring   # kube-prometheus-stack + Loki + Fluent Bit, pinned versions
make build        # carmelor/python-ct-app:01-basic (local build)
make push         # push to Docker Hub (optional: images are already public)
make deploy       # namespace + Service + Deployment, waits for readiness
make traffic      # in-cluster traffic generator
```

The images are published on Docker Hub (`carmelor/python-ct-app`, one tag per
branch), so `make deploy` pulls them directly — no `kind load` needed. To
(re)publish after changing the code:

```bash
git checkout 01-basic && make build && make push
git checkout 02-observability && make build && make push
git checkout 03-fix && make build && make push
```

Optional: use `git worktree add ../demo-02 02-observability` etc. to keep all
branches checked out simultaneously for image prebuilding. The primary workflow
above (plain `git checkout`) is enough.

## Grafana: datasource and dashboard (manual, before the talk)

The Prometheus datasource is provisioned by the kube-prometheus-stack chart
with uid `prometheus`. Add Loki manually:

1. `make grafana` → <http://localhost:3000>
2. Get the admin password: `kubectl get secret -n monitoring kube-prometheus-stack-grafana -o jsonpath='{.data.admin-password}' | base64 -d`
3. Connections → Data sources → Add Loki: URL `http://loki-gateway.monitoring.svc:80`, uid **`loki`** (dashboard panels reference this uid). Add HTTP header `X-Scope-OrgId: demo` — the Loki gateway requires it even with multi-tenancy disabled.
4. Dashboards → New → Import → paste
   `infra/monitoring/grafana/dashboards/python-app.json` (Python Application
   Overview) and `infra/monitoring/grafana/dashboards/postgres.json`
   (PostgreSQL Overview).

Demo credentials are chart-generated and local to your laptop; nothing here
is committed or production-relevant.

## Everyday commands

```bash
kubectl scale deployment python-app --replicas=3 -n demo   # scale live (survives later applies)
kubectl rollout status deployment/python-app -n demo
kubectl rollout undo deployment/python-app -n demo        # rollback v3 -> v2
kubectl logs -n demo deploy/traffic-generator --tail 20   # hostname distribution across Pods
make stop-traffic
make grafana / make prometheus / make alertmanager        # UI port-forwards
make test                                                 # local pytest
make clean                                                # delete ONLY the python-demo kind cluster
```

The Deployment manifest deliberately omits `spec.replicas` (default 1) so CLI
scaling is never reset by `kubectl apply` of a newer branch's manifest.

## Architecture notes (PostgreSQL)

- PostgreSQL runs in namespace `storage` (`infra/postgres.yaml`), reached
  directly at `postgres.storage.svc.cluster.local:5432` with `max_connections=35`
  (32 usable after the superuser reserve; 4 replicas x 7 registry
  connections fit, the 5th does not). The app connects as
  the non-superuser `appuser` account; migrations run as the database owner
  and create `appuser` with the minimum required privileges.
- All database access goes through a bounded, thread-safe connection
  registry (`app/registry.py`): 7 connections per Pod, created lazily and
  never closed. A request acquires one connection exclusively; if creation
  is rejected by PostgreSQL it falls back to existing connections, and if
  all are busy it queues. Requests queued longer than `DB_ACQUIRE_TIMEOUT`
  (default 1 s) return HTTP 503; a rejected creation also starts a 10 s
  cooldown so a saturated PostgreSQL is not hammered with retries. Each
  request holds its connection for `DB_QUERY_DELAY` (default 500 ms) to
  simulate a realistic workload. Probes stay minimal so Pods remain Ready
  during exhaustion — the failure surfaces as 503 on business requests.
  Fixed on `03-fix`: idle connections are reused before creating new ones
  and the per-Pod budget is 6 (5 x 6 = 30 fits the 32 usable slots).
- SQL migrations live in `migrations/` and are **baked into the app image**.
- An init container runs `python -m app.migrate` (same image as the app)
  **before** the app container starts; the SQL is idempotent, so it is safe
  on every Pod start. Seed data: the original three sample orders plus
  generated ones (ids 1-50).
- `GET /orders` paginates server-side: `?offset=0&limit=20` (limit 1-100).
- `/readyz` also verifies the database; `/healthz` stays minimal.
- Demo credentials (`orders/orders`) are in the manifests, local cluster only.
- `make test` starts a disposable PostgreSQL container, applies migrations
  and runs pytest against it.

## Troubleshooting

- **Pod `ImagePullBackOff`**: check Docker Hub reachability; images are pulled
  from `carmelor/python-ct-app` (public, no pull secret needed).
- **503s on part of the traffic after scaling to 5 replicas (branches 01/02)**:
  the connection registry holds 7 connections per Pod (4 x 7 = 28 of the 32
  usable slots); the 5th Pod only gets ~4 connections, so its requests
  queue and some time out with 503 (partial degradation — the other Pods
  keep serving). Confirm in PostgreSQL: `kubectl exec -n storage deploy/postgres -- psql -U orders -d
  orders -c "SELECT count(*) FROM pg_stat_activity"` at ~32, then
  `FATAL: sorry, too many clients already`, `connection_fallback` and
  `connection_acquire_timeout` events in the app logs (Loki). Fixed on
  `03-fix` (reuse-first + per-Pod budget of 6).
- **Dashboard metrics empty**: check branch is `02-observability`/`03-fix`,
  and Prometheus → Status → Targets shows `demo/python-app/...` targets for all
  replicas.
- **Loki logs missing**: `kubectl logs -n monitoring -l app.kubernetes.io/name=fluent-bit`.
- **Wrong cluster**: all commands target context `kind-python-demo`; check `kubectl config current-context`.

## Cleanup

`make clean` deletes the kind cluster `python-demo` only; it never touches
other clusters. To remove just the app: `kubectl delete namespace demo`.

See [DEMO.md](DEMO.md) for the presenter runbook.
