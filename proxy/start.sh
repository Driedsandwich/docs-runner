#!/bin/sh
set -eu
umask 077
printf '%s' "$1" | base64 -d > /tmp/squid.conf
/usr/lib/squid/security_file_certgen -c -s /tmp/ssl_db -M 4MB >/dev/null 2>&1
exec /usr/sbin/squid -N -f /tmp/squid.conf
