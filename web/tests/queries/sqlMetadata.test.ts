import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { server } from '@tests/mock/server'
import { useSqlMetadata } from '@/queries/sqlMetadata'
import { createWrapper } from '@tests/utils'

const DICTIONARY = { functions: [], keywords: [], types: [] }

/** Answers each request with the next status, then keeps giving the last one. */
function answer(statuses: number[]) {
  const calls = { count: 0 }
  server.use(
    http.get('/api/workspaces/:ws/sql-metadata', () => {
      const status = statuses[Math.min(calls.count++, statuses.length - 1)]
      return status === 200
        ? HttpResponse.json(DICTIONARY)
        : HttpResponse.json({ error: 'unavailable', message: 'nope' }, { status })
    }),
  )
  return calls
}

function renderMetadata() {
  const { queryClient, wrapper } = createWrapper()
  const { result } = renderHook(() => useSqlMetadata('acme-analytics'), { wrapper })
  return { queryClient, result }
}

afterEach(() => vi.useRealTimers())

describe('useSqlMetadata() with no compute running', () => {
  it('asks again until an agent answers, then stops', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const calls = answer([503, 503, 200])
    const { queryClient, result } = renderMetadata()
    await waitFor(() => expect(result.current.isError).toBe(true))

    await vi.advanceTimersByTimeAsync(10_000)
    await waitFor(() => expect(calls.count).toBe(2))
    await vi.advanceTimersByTimeAsync(10_000)
    await waitFor(() => expect(result.current.data).toEqual(DICTIONARY))

    await vi.advanceTimersByTimeAsync(60_000)
    expect(calls.count).toBe(3)
    queryClient.clear()
  })

  it.each([404, 504])('does not ask again after a %i', async (status) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const calls = answer([status])
    const { queryClient, result } = renderMetadata()
    await waitFor(() => expect(result.current.isError).toBe(true))

    await vi.advanceTimersByTimeAsync(60_000)
    expect(calls.count).toBe(1)
    queryClient.clear()
  })
})
