#!/bin/sh
# Keep the Docs Runner demo up: start missing containers, and restart them if the public health check fails twice.
# Install as /usr/local/bin/docsrunner-keepup.sh; reads DOCSRUNNER_DOMAIN from /opt/docs-runner/.env.
set -u
ENV=/opt/docs-runner/.env
C="docker compose --env-file $ENV -f /opt/docs-runner/deploy/compose.yaml"
cd /opt/docs-runner || exit 1
# The traffic cap (docsrunner-egress.sh) closed the demo; only an operator reopens it.
[ -e /var/lib/docsrunner/egress.stopped ] && exit 0
DOMAIN=$(sed -n 's/^DOCSRUNNER_DOMAIN=//p' "$ENV" | head -1)
[ -n "$DOMAIN" ] || { logger -t docsrunner-keepup "DOCSRUNNER_DOMAIN missing in $ENV"; exit 1; }
$C up -d web caddy >/dev/null 2>&1
ok() { curl -fsS --max-time 10 --resolve "$DOMAIN:443:127.0.0.1" "https://$DOMAIN/healthz" >/dev/null 2>&1; }
if ok; then exit 0; fi
sleep 20
if ok; then exit 0; fi
[ -e /var/lib/docsrunner/egress.stopped ] && exit 0
logger -t docsrunner-keepup "health check failed twice; restarting web and caddy"
$C restart web caddy >/dev/null 2>&1
