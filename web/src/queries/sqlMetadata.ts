import { useQuery } from "@tanstack/react-query";
import { ApiError } from "@/api/client";
import { sqlMetadataApi } from "@/api/sqlMetadata";

// The DuckDB function/keyword/type dictionary is static per agent version, so
// cache it for the session — per agent, since agents on different runtimes run
// different DuckDB versions. A 503 (no agent connected) is left as an error —
// the editor falls back to its static keyword list rather than caching empties —
// and asked again until an agent answers, however its compute was started. Only
// a 503: a 504 has already run queries on an agent, and repeating it would keep
// that agent from idling out.
export function useSqlMetadata(ws: string, agentId?: string) {
  return useQuery({
    queryKey: ["workspace", ws, "sql-metadata", agentId ?? "auto"],
    queryFn: () => sqlMetadataApi.get(ws, agentId),
    enabled: !!ws,
    staleTime: Infinity,
    retry: false,
    refetchInterval: ({ state: { error } }) =>
      error instanceof ApiError && error.status === 503 ? 10_000 : false,
  });
}
