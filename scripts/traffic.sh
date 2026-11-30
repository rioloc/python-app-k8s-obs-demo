#!/usr/bin/env bash
# Traffic helper for the demo. Prefer `make traffic` (in-cluster generator,
# traverses the Service). This host-side script is a fallback that also works
# only inside the cluster network via `kubectl exec` in the traffic-generator.
set -euo pipefail

# Show which Pods served recent requests (hostname distribution):
kubectl logs -n demo deploy/traffic-generator --tail 20 | grep '"hostname"'

echo
echo "Port-forward is NOT used for load balancing: it pins to a single Pod."
echo "To send traffic from your host through the Service, use instead:"
echo "  kubectl run curl -n demo --rm -it --image=curlimages/curl:8.11.1 --restart=Never -- \\"
echo "    curl -s http://python-app.demo.svc.cluster.local/"
