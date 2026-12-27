# log-agent

Log shipper for hosts that are not drayve hosts. Same sender behaviour as the drayve
`light` profile: login, host label, write-ahead log for outages.

Every IPv4 and IPv6 address in a line becomes `[ip]` before the line is buffered or sent, always on, with the expressions
of `monitoring_log_mask_ips` (limits: `docs/configuration.md`). Not recognised: addresses with dashes in provider host
names (`192-0-2-7.dyn.example.net`), IPv6 with URL-encoded colons (`%3A`) and IPv6 reverse names (`ip6.arpa`). Logs on the host itself stay unchanged. Other personal
data (mail addresses, user names) is not touched: drop such containers in `discovery.relabel "containers"`. A new source
must forward to `loki.process.mask_ips.receiver`, never to `loki.write`.

1. `cp agent.env.example agent.env`, set `LOKI_URL`, `LOKI_USER` (one login per host, issued by the centre),
   `HOST_LABEL`.
2. `mkdir -p secrets && umask 077 && printf '%s' '<password>' > secrets/loki-password` (do not commit; the password is
   the one whose htpasswd hash sits in the centre's `monitoring_loki_ingest_users`).
3. A name that resolves only inside a tunnel or LAN: add `extra_hosts: ["name:IP"]` to the service.
4. `docker compose up -d`. Check: `docker logs log-agent` shows no `error` lines; in the centre's Grafana (Explore, Loki)
   `{host="<HOST_LABEL>"}` returns lines of the last minutes.

Buffer: lines the centre does not accept wait in the `alloy_data` volume for at most 48 h (`max_segment_age` in
`config.alloy`) and are sent in order afterwards. An Alloy restart during an outage may lose the buffered lines (observed
with v1.21.3, see the drayve CHANGELOG entry).
