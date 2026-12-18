import { render } from '@testing-library/react'
import { MutationCache, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createRouter, createMemoryHistory, RouterProvider } from '@tanstack/react-router'
import { routeTree } from '@/router'
import { offerComputeOnError } from '@/features/compute/computeRequest'

export function createTestQueryClient() {
  return new QueryClient({
    // As in the app: an action refused for want of compute opens Start compute.
    mutationCache: new MutationCache({ onError: offerComputeOnError }),
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity },
      mutations: { retry: false },
    },
  })
}

export function renderWithProviders({ initialRoute = '/login' }: { initialRoute?: string } = {}) {
  const queryClient = createTestQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: [initialRoute] }),
    defaultPendingMinMs: 0,
  })

  return {
    ...render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    ),
    queryClient,
    router,
  }
}

export function createWrapper() {
  const queryClient = createTestQueryClient()
  return {
    queryClient,
    wrapper: function Wrapper({ children }: { children: React.ReactNode }) {
      return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    },
  }
}

export * from '@testing-library/react'
