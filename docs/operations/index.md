---
type: overview
---

# Operate

Watch a running deployment through metrics, traces and the audit log, drill its failover, and fix what goes wrong on the
host.

**Start here:** [Monitoring](monitoring.md) · [Troubleshoot the deployment](troubleshooting.md)

## In this section

<!-- section-index:start -->
<!-- vale off -->
| Page | What it covers |
|---|---|
| [Monitoring](monitoring.md) | DuckHaven exports Prometheus metrics for alerting, records every query in History and every access change in the audit log, and gives each agent a monitoring page. |
| [Distributed tracing](tracing.md) | DuckHaven emits OpenTelemetry traces alongside the Prometheus metrics. |
| [HA failover runbook](ha-failover.md) | Run three drills that prove the highly-available control plane survives losing its Postgres primary or an API replica, and never runs background work twice. |
| [Troubleshoot the deployment](troubleshooting.md) | Find what you see on the control-plane host, behind your proxy or on the network, then follow what to do. |
<!-- vale on -->
<!-- section-index:end -->
