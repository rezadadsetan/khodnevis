#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:-docker}
image=${2:-falgoosh:pilot1}
[[ "$mode" == docker || "$mode" == pod ]] || exit 2
if [[ "$mode" == pod ]]; then
  : "${2:?Supply a registry image:tag}"
  : "${NAMESPACE:?Set NAMESPACE to the target namespace}"
  [[ "$image" =~ ^[a-zA-Z0-9._:/-]+$ ]] || exit 2
  kubectl get namespace "$NAMESPACE" >/dev/null
fi
docker build -f deploy/Dockerfile -t "$image" .
if [[ "$mode" == pod ]]; then docker push "$image"; fi
read -rsp 'Portal password (ASCII, at least 12 characters): ' APP_PASSWORD
echo
[[ "$APP_PASSWORD" =~ ^[[:graph:]]{12,}$ ]] || exit 2
read -rsp 'Gemini API key(s), comma separated: ' GEMINI_API_KEYS
echo
[[ -n "$GEMINI_API_KEYS" ]] || exit 2
export APP_PASSWORD GEMINI_API_KEYS
if [[ "$mode" == docker ]]; then
  docker run -d --name falgoosh --restart unless-stopped --cpus=8 --memory=16g     --env APP_PASSWORD --env GEMINI_API_KEYS -p 127.0.0.1:8080:8080     -v falgoosh-data:/data "$image"
  for attempt in {1..30}; do
    if curl -fsS http://127.0.0.1:8080/index.html >/dev/null 2>&1; then exit 0; fi
    if [[ "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/api/config || true)" == 401 ]]; then exit 0; fi
    sleep 2
  done
  docker logs --tail 20 falgoosh
  exit 1
fi
kubectl -n "$NAMESPACE" create secret generic falgoosh-env --from-env-file=/dev/stdin --dry-run=client -o yaml <<EOF | kubectl -n "$NAMESPACE" apply -f -
APP_PASSWORD=$APP_PASSWORD
GEMINI_API_KEYS=$GEMINI_API_KEYS
EOF
sed "s|IMAGE_PLACEHOLDER|$image|" deploy/pod.yaml | kubectl -n "$NAMESPACE" apply -f -
kubectl -n "$NAMESPACE" rollout status deployment/falgoosh --timeout=10m
