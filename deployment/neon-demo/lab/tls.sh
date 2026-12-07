#!/bin/sh
set -eu
if [ ! -f /tls/server.crt ]; then
    openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj /CN=db -addext subjectAltName=DNS:db,DNS:localhost -keyout /tls/server.key -out /tls/server.crt >/dev/null 2>&1
    chown postgres:postgres /tls/server.key
    chmod 600 /tls/server.key
    chmod 644 /tls/server.crt
fi
exec /usr/local/bin/docker-entrypoint.sh "$@"
