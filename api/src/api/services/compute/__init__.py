"""Compute: provision agents on demand and terminate them when idle.

Every agent is created here. The control plane writes the agent's row, mints a
single-use bootstrap token for it, and asks a backend to start the container; the
agent dials home with the token and registers (`routers/agents_ws.py`). The reaper
tears it down when it goes idle.

Structure mirrors the repo's existing seams rather than introducing new ones:

* Backends are selected by the ``provider`` string (like ``Schedule.job_type``),
  not a class hierarchy. ``backends.get_backend`` returns the one concrete backend,
  typed as the ``ComputeBackend`` Protocol that each backend is tested against.
* The idle/leak reaper is a leader-elected loop (Postgres advisory lock) exactly
  like ``sql_sessions.reaper`` and the scheduler/scanner.
* Elastic lifecycle lives on ``Agent`` rows in Postgres (I9); the cloud is
  reconciled *to* Postgres, never trusted as a second source of truth.
"""
