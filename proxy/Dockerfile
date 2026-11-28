FROM debian:bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends squid-openssl ca-certificates openssl mawk \
    && rm -rf /var/lib/apt/lists/*
RUN install -d -o root -g proxy -m 0750 /etc/squid/ca \
    && openssl req -x509 -newkey rsa:2048 -sha256 -days 3650 -noenc \
        -subj "/CN=Docs Runner Egress CA" \
        -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
        -addext "keyUsage=critical,keyCertSign,cRLSign" \
        -out /etc/squid/ca/docsrunner.crt -keyout /etc/squid/ca/docsrunner.key \
    && chown root:proxy /etc/squid/ca/docsrunner.key \
    && chmod 0640 /etc/squid/ca/docsrunner.key \
    && chmod 0644 /etc/squid/ca/docsrunner.crt
COPY proxy/request.awk /usr/local/libexec/docsrunner-request.awk
COPY --chmod=755 proxy/start.sh /usr/local/bin/docsrunner-proxy
USER proxy
ENTRYPOINT ["/usr/local/bin/docsrunner-proxy"]

