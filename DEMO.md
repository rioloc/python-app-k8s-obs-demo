# Presenter runbook — Deploy Python App in Kubernetes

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
kubectl apply -f manifests/slowtraffic.yaml             # calm baseline: ~0.33 req/s
kubectl rollout status deployment/slow-traffic-generator -n demo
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

Start from the calm baseline: the slow generator opens 5 new connections
every 15 s — slower than the 10 s idle timeout, so sessions are reaped
before the next burst. Everything looks healthy (a few sessions, no errors).

Kick off the failure by deploying the fast generator (~5 req/s, one new
PostgreSQL connection per request; it runs alongside the slow one):

```bash
kubectl apply -f manifests/traffic.yaml
kubectl rollout status deployment/traffic-generator -n demo
```

The 32 usable slots fill in ~7 s. Then PostgreSQL starts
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

In Grafana (dashboard "Python Application Overview"):

- *Database connection utilization* sawtooths against the 35-connection cap.
- *PostgreSQL sessions: idle vs active* — the leaked sessions are **idle**.
- *HTTP 5xx error rate* spikes intermittently; `PythonAppHighErrorRate` fires.
- *DB connections created* keeps climbing at ~5/s — one per request.
- *Database connection errors* counts the `too many clients` failures.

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

## Timing

Intro 1' → part 1 8' → part 2 7' → part 3 5' → takeaways 2' → buffer 7'.
