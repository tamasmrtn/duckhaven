# Ways a benchmark here has lied

Check these before believing a surprising number. Each one has cost a rerun.

| Trap | Symptom | What to do |
|---|---|---|
| Heat | DuckDB time moves ±25% on a laptop | Only compare arms from one ABBA run; look at `host` in the resource rows |
| Another stack on the host | Agents vanish ~30 s after start | One DuckHaven stack at a time; `perfgate.py` refuses otherwise |
| Tests or builds during a run | One pass is slow throughout | Run nothing else; no `make test`, no image builds, no pre-commit |
| Laptop suspends | Polaris 403, "Access Key Id does not exist" | Run under `systemd-inhibit`; restart Polaris and redo the pass |
| Stale session holds memory | `reserved_memory_bytes` far below the other arm | The runner uses a fresh agent per block; if you probe by hand, do too |
| Result cache | Warm times near zero | Off in both arms; measure the cache as its own comparison |
| Different runtimes | A "code" gain that is really DuckDB | Both arms on 2.0, loaded by 2.0; `--runtime own` only as a separate report |
| Concurrent opens on a stopped agent | Every statement 503 | Start the agent with one session first |
| `AGENT_IMAGE` set in an env file | Both arms run one agent image | The arms use their own env files; check `docker ps` while running |
| `DROP TABLE` on Iceberg in a loop | Polaris stops answering after many purges | Write to new names, remove the stack's volumes afterwards |
| Host out of disk | Random failures at high scale | `df -h` before SF10 and up; each arm holds its own copy |
| zsh | Loops over `$var` do not split | Wrap such commands in `bash -c` |
| `pkill -f` | Kills your own shell | Kill by PID or container name |
| REST cell | 3-12 ms calls "FAIL" by +17% with identical API code | Read it as noise unless the absolute gap repeats in an A/A run |

Differences between arms that are real but not your change: each arm writes its own data
with its own DuckDB (file layout differs), and runs its release's own Postgres, Polaris and
object store images (`meta.json` lists them). If a cell moves and the code cannot explain
it, look there.
