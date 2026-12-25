# API and Python tuning

From the linked documentation (read 2026-12-25) plus what has held up here.

## FastAPI and Pydantic

- `async def` runs on the event loop; plain `def` runs in a threadpool. One blocking call
  inside `async def` stalls every request. A plain helper called from `async def` runs on
  the loop. ([FastAPI](https://fastapi.tiangolo.com/async/))
- Declare a response model so Pydantic serialises directly; without one `jsonable_encoder`
  runs first. A custom orjson response class is usually worse than a response model.
  ([custom responses](https://fastapi.tiangolo.com/advanced/custom-response/))
- Build a `TypeAdapter` once at module level; `model_validate_json` beats
  `json.loads` + `model_validate`; tagged unions beat plain unions (the agent frames).
  ([Pydantic](https://pydantic.dev/docs/validation/latest/concepts/performance/))
- Prefer pure ASGI middleware to `BaseHTTPMiddleware`, which adds a task and a stream per
  request. (Starlette's docs could not be fetched when this was written; measure it.)

## SQLAlchemy and asyncpg

- Each session cycle is checkout + pre-ping + BEGIN + COMMIT/ROLLBACK: several round trips
  before any useful query. Fewer, longer-lived sessions per request is usually the biggest
  win. ([pooling](https://docs.sqlalchemy.org/en/21/core/pooling.html))
- The pool resets with `rollback()` on return. Defaults here: `db_pool_size=5`,
  `db_max_overflow=10`, pre-ping on.
- `selectinload` for collections; `raiseload("*")` in a test exposes N+1s.
  ([loading](https://docs.sqlalchemy.org/en/21/orm/queryguide/relationships.html))
- asyncpg caches prepared statements per connection (the dialect's
  `prepared_statement_cache_size`, 100).
- Count statements with Postgres `log_statement='all'` rather than reading the ORM code.

## Event loop, threads, processes

- CPU work over a few ms belongs off the loop; a thread hop costs more than work under
  ~3 ms (the reason tiny pages decode inline).
- `loop.set_debug(True)` logs callbacks slower than `slow_callback_duration` (100 ms
  default). ([asyncio](https://docs.python.org/3/library/asyncio-dev.html))
- DuckDB releases the GIL while executing; Python-side row conversion does not.
- The API is one process and saturates about one core; throughput then falls. Workers are
  not free: per-process state (result waiters, agent sockets, pool) assumes routing works.
  Read `docs/deployment/` on HA before proposing more.
