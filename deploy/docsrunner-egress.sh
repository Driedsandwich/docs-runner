#!/bin/sh
# Cap what the demo host sends to the internet.
# Sets a send-rate limit on the default-route interface, counts transmitted bytes per calendar
# month (UTC) across reboots, and closes the public endpoint once the monthly limit is reached:
# the keep-up timer is disabled and Caddy is stopped. It never reopens by itself.
# Install as /usr/local/bin/docsrunner-egress.sh with docsrunner-egress.service and .timer.
# Settings: DOCSRUNNER_EGRESS_LIMIT_BYTES and DOCSRUNNER_EGRESS_RATE, for example in
# /etc/default/docsrunner-egress (read by the service).
# To reopen: wait for the next month or raise the limit above this month's count
# (/var/lib/docsrunner/egress.state, third field), then remove /var/lib/docsrunner/egress.stopped
# and run: systemctl enable --now docsrunner-keepup.timer
# If egress.stopped says "unchecked", "unreadable" or "unwritable", first fix what the journal
# (tag docsrunner-egress) names: the network interface, the limit setting, or the state file
# ("YYYY-MM <tx_bytes> <bytes sent this month>", in decimal without leading zeros).
set -u
LIMIT=${DOCSRUNNER_EGRESS_LIMIT_BYTES:-10737418240}   # 10 GiB per month
RATE=${DOCSRUNNER_EGRESS_RATE:-50mbit}
STATE_DIR=/var/lib/docsrunner
STATE=$STATE_DIR/egress.state
STOP=$STATE_DIR/egress.stopped
C="docker compose --env-file /opt/docs-runner/.env -f /opt/docs-runner/deploy/compose.yaml"
log() { logger -t docsrunner-egress "$*"; }
# Plain decimal numbers only: no sign, no leading zero (shell arithmetic would read it as octal).
number() { case "$1" in 0) return 0 ;; ''|0*|*[!0-9]*) return 1 ;; esac; [ ${#1} -le 18 ]; }
# A calendar month (YYYY-MM) that is not later than the current one.
month() {
    case "$1" in [1-9][0-9][0-9][0-9]-0[1-9]|[1-9][0-9][0-9][0-9]-1[0-2]) ;; *) return 1 ;; esac
    [ "${1%-*}${1#*-}" -le "$(date -u +%Y%m)" ]
}
FAILED=0

mkdir -p "$STATE_DIR" || { log "cannot create $STATE_DIR"; FAILED=1; }
close() {
    [ -e "$STOP" ] || echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $1" > "$STOP" || { log "cannot write $STOP"; FAILED=1; }
    CLOSE=1
}
CLOSE=0

IF=$(ip -o route show default | awk '{for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit }}')
NOW=
[ -z "$IF" ] || NOW=$(cat "/sys/class/net/$IF/statistics/tx_bytes" 2>/dev/null)
if [ -z "$IF" ]; then
    log "no default-route interface; closing the public endpoint"
    close "unchecked"
elif ! number "$LIMIT"; then
    log "invalid DOCSRUNNER_EGRESS_LIMIT_BYTES; closing the public endpoint"
    close "unchecked"
elif ! number "$NOW"; then
    log "cannot read the transmit counter of $IF; closing the public endpoint"
    close "unchecked"
else
    tc qdisc replace dev "$IF" root tbf rate "$RATE" burst 256kb latency 400ms 2>/dev/null ||
        log "could not set the send rate on $IF"
    MONTH=$(date -u +%Y-%m)
    if [ -r "$STATE" ]; then
        read -r S_MONTH S_LAST S_TOTAL < "$STATE" || true
    else
        log "no traffic count in $STATE; counting this month from now"
        S_MONTH=$MONTH; S_LAST=$NOW; S_TOTAL=0
    fi
    if ! month "${S_MONTH:-}" || ! number "${S_LAST:-}" || ! number "${S_TOTAL:-}"; then
        # A damaged count must not reopen the month's budget.
        log "unreadable traffic count in $STATE; closing the public endpoint"
        close "unreadable"
    else
        if [ "$NOW" -ge "$S_LAST" ]; then DELTA=$((NOW - S_LAST)); else DELTA=$NOW; fi   # counter resets on reboot
        [ "$S_MONTH" = "$MONTH" ] || S_TOTAL=0
        TOTAL=$((S_TOTAL + DELTA))
        if ! { echo "$MONTH $NOW $TOTAL" > "$STATE.tmp" && mv "$STATE.tmp" "$STATE"; }; then
            # Without a saved count the month's total cannot be kept.
            log "cannot write $STATE; closing the public endpoint"
            FAILED=1
            close "unwritable"
        elif [ "$TOTAL" -ge "$LIMIT" ] && [ ! -e "$STOP" ]; then
            log "sent $TOTAL bytes this month (limit $LIMIT); closing the public endpoint"
            close "$TOTAL"
        fi
    fi
fi

if [ -e "$STOP" ] || [ "$CLOSE" = 1 ]; then
    systemctl disable --now docsrunner-keepup.timer >/dev/null 2>&1 || { log "could not disable the keep-up timer"; FAILED=1; }
    $C stop caddy >/dev/null 2>&1 || { log "could not stop caddy"; FAILED=1; }
    if RUNNING=$($C ps --status running -q caddy 2>/dev/null); then
        [ -z "$RUNNING" ] || { log "caddy is still running"; FAILED=1; }
    else
        log "could not check caddy"; FAILED=1
    fi
fi
exit "$FAILED"
