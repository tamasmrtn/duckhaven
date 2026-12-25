# Finding where the time goes

Bring up one arm and keep it up: `perfgate.py up cand` (`down cand` when done). The API is
on localhost:8000; containers are `dhperf-cand-api-1`, `-postgres-1`, and `dh-agent-*`.

Start from the cheapest question that splits the problem.

| Question | How |
|---|---|
| Is it DuckDB or DuckHaven? | `server_ms - latency_ms`, and `client_ms - server_ms`, in `results.jsonl`; `engine` arm for DuckDB alone |
| How many database round trips? | `ALTER SYSTEM SET log_statement='all'; SELECT pg_reload_conf();` in the arm's Postgres, one request, count the log lines. Reset after |
| Where in the request? | Tempo through Grafana on :3000; search `{ resource.service.name = "duckhaven-api" && kind = server }` |
| How much CPU per statement? | cgroup `cpu.stat` `usage_usec` before and after N statements, divided by N |
| Which Python function? | Microbenchmark it inside the image: `docker exec -i <c> python - < probe.py` |
| Which DuckDB operator? | The stored profile tree, or `EXPLAIN ANALYZE` |
| Memory | cgroup `memory.stat` `anon`; `memory.peak` if a spike between samples matters |
| Thread count | cgroup `pids.current` against the agent's `pids_limit` |

Limits found here:

- The images have no shell and the agent's root filesystem is read-only. Pipe scripts to
  `docker exec -i <container> python -`. The API's entrypoint sets up environment: use
  `python -m api.entrypoint python /tmp/x.py` when a script needs settings.
- [py-spy](https://github.com/benfred/py-spy) needs `SYS_PTRACE`; add `cap_add` in the
  arm's `override.yml`, never in `deploy/`. It truncated stacks here. `--gil` misses
  native code that released the GIL, which includes DuckDB.
- `cProfile` misattributes coroutine and greenlet time.
- Profile with the same CPU limits as the benchmark, and take profiling overrides out
  before a gate run.
