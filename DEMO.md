# Presenter runbook — Deploy Python App in Kubernetes

Everything above the line is done **before** the talk (cluster, monitoring,
Grafana datasource, imported dashboard, images preloaded). At demo start,
namespace `demo` and the app must not exist:

```bash
kubectl delete namespace demo --ignore-not-found   # before the talk, if rehearsing
```

## 1. Containerization & Kubernetes deployment (~14 min, branch 01-basic)

```bash
git checkout 01-basic
cat Dockerfile                      # walk through: slim image, non-root, 1 worker
docker build -t carmelor/python-ct-app:01-basic .   # explicit Docker command for the first build
docker run --rm -p 8000:8000 carmelor/python-ct-app:01-basic &   # optional: run locally, curl /healthz
kubectl apply -f manifests/namespace.yaml      # explicit kubectl commands first
kubectl apply -f manifests/postgres.yaml       # PostgreSQL in namespace storage
kubectl rollout status deployment/postgres -n storage
kubectl create configmap python-app-migrations --from-file=migrations/ -n demo \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f manifests/service.yaml -f manifests/deployment.yaml
kubectl rollout status deployment/python-app -n demo
kubectl get pods -n demo -o wide    # or K9s: explore the cluster; note the
                                    # migrations sidecar in each python-app Pod
kubectl scale deployment python-app --replicas=3 -n demo
kubectl get pods -n demo -w         # watch new replicas become Ready
kubectl apply -f manifests/traffic.yaml          # reads every 3s, one order every 5s
kubectl logs -n demo deploy/traffic-generator --tail 10   # one created order per line
# pagination: kubectl run curl -n demo --rm -it --image=curlimages/curl:8.11.1 --restart=Never -- \
#   curl 'http://python-app.demo.svc.cluster.local:8000/orders?offset=40&limit=10'
```

## 2. Application observability (~6 min, branch 02-observability)

```bash
git checkout 02-observability
git diff 01-basic -- app/ manifests/          # show the concise diff
make build                                    # carmelor/python-ct-app:02-observability
make push
make deploy                                   # rolling update, all 3 replicas stay available
kubectl rollout status deployment/python-app -n demo
kubectl port-forward -n demo svc/python-app 8000:8000 &
curl localhost:8000/metrics                   # raw Prometheus exposition
```

In Grafana (dashboard "Python Application Overview"): request rate, p95
latency, requests per Pod. In Loki (`Explore`): `{namespace="demo"} | json`.

## 3. Troubleshooting & recovery (~5 min, branch 03-failure)

The bug is hidden at 3 replicas: everything looks healthy. It appears only
when scaling up.

```bash
git checkout 03-failure
git diff 02-observability -- manifests/pgbouncer.yaml   # the undersized pool
make build                                             # carmelor/python-ct-app:03-failure
make push
make deploy
kubectl scale deployment python-app --replicas=5 -n demo
kubectl get pods -n demo -w        # the two NEW replicas never become Ready
```

The app keeps 2 pooled connections per Pod; branch 03 shrinks PgBouncer's
`max_client_conn` to 10, so the 5th Pod cannot open its pool:

```bash
kubectl logs -n demo <new-pod> -c python-app   # PoolTimeout
kubectl logs -n storage deploy/pgbouncer       # no more connections allowed (max_client_conn)
```

In Grafana (Python Application Overview): *Ready versus desired replicas*
diverges — kube-state-metrics shows available < desired. The alert
`PythonAppReplicasUnavailable` fires (for: 1m). Existing Pods keep serving:
the failure is specific to new replicas, which is what makes it sneaky.

Recover (choose one):

```bash
# A) scale back down (quick fix — saturation disappears)
kubectl scale deployment python-app --replicas=3 -n demo

# B) roll back the pgbouncer sizing to the healthy v2 values
kubectl rollout undo deployment/pgbouncer -n storage
kubectl rollout status deployment/pgbouncer -n storage
# then delete the NotReady pods (or restart the deployment) so they retry:
kubectl rollout restart deployment/python-app -n demo
kubectl rollout status deployment/python-app -n demo   # 5/5 Ready
```

Note for the audience: after a manual `rollout undo`, the v3 manifest in Git
is ahead of the cluster — in a real GitOps workflow the declarative source
must be reconciled (revert the commit). We deliberately do not re-apply v3.

## Timing

Intro 1' → part 1 14' → part 2 6' → part 3 5' → takeaways 1' → buffer 3'.
