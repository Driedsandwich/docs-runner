#!/bin/sh
# Cap what the demo host sends to the internet.
# Sets a send-rate limit on the default-route interface, counts transmitted bytes per calendar
# month (UTC) across reboots, and closes the public endpoint once the monthly limit is reached:
# the keep-up timer is disabled and Caddy is stopped. It never reopens by itself.
# Install as /usr/local/bin/docsrunner-egress.sh with docsrunner-egress.service and .timer.
# To reopen after a stop: remove /var/lib/docsrunner/egress.stopped, then
#   systemctl enable --now docsrunner-keepup.timer
set -u
LIMIT=${DOCSRUNNER_EGRESS_LIMIT_BYTES:-10737418240}   # 10 GiB per month
RATE=${DOCSRUNNER_EGRESS_RATE:-50mbit}
STATE_DIR=/var/lib/docsrunner
STATE=$STATE_DIR/egress.state
STOP=$STATE_DIR/egress.stopped
C="docker compose --env-file /opt/docs-runner/.env -f /opt/docs-runner/deploy/compose.yaml"

IF=$(ip -o route show default | awk '{for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit }}')
[ -n "$IF" ] || { logger -t docsrunner-egress "no default-route interface"; exit 1; }
tc qdisc replace dev "$IF" root tbf rate "$RATE" burst 256kb latency 400ms 2>/dev/null ||
    logger -t docsrunner-egress "could not set the send rate on $IF"

mkdir -p "$STATE_DIR"
NOW=$(cat "/sys/class/net/$IF/statistics/tx_bytes")
MONTH=$(date -u +%Y-%m)
if [ -r "$STATE" ]; then
    read -r S_MONTH S_LAST S_TOTAL < "$STATE"
else
    S_MONTH=$MONTH; S_LAST=$NOW; S_TOTAL=0
fi
if [ "$NOW" -ge "$S_LAST" ]; then DELTA=$((NOW - S_LAST)); else DELTA=$NOW; fi   # counter resets on reboot
[ "$S_MONTH" = "$MONTH" ] || S_TOTAL=0
TOTAL=$((S_TOTAL + DELTA))
echo "$MONTH $NOW $TOTAL" > "$STATE.tmp" && mv "$STATE.tmp" "$STATE"

if [ "$TOTAL" -ge "$LIMIT" ] && [ ! -e "$STOP" ]; then
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $TOTAL" > "$STOP"
    logger -t docsrunner-egress "sent $TOTAL bytes this month (limit $LIMIT); closing the public endpoint"
fi
if [ -e "$STOP" ]; then
    systemctl disable --now docsrunner-keepup.timer >/dev/null 2>&1
    $C stop caddy >/dev/null 2>&1
fi
exit 0
