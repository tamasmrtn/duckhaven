import '@testing-library/jest-dom/vitest'
import { beforeAll, afterEach, afterAll, vi } from 'vitest'
import { server } from './mock/server'
import { resetMockState } from '@/mock/reset'
import { dismissComputeRequest } from '@/features/compute/computeRequest'
import { loadEngine } from '@/features/dashboards/charts/loadEngine'
import { created } from './charts'

beforeAll(() => server.listen({ onUnhandledFrame: 'warn' }))
afterEach(() => {
  server.resetHandlers()
  resetMockState()
  window.localStorage.clear()
  // The Start compute request is app-wide state; no test inherits one.
  dismissComputeRequest()
})
afterAll(() => server.close())

// Monaco doesn't work in jsdom; stub it out globally
vi.mock('@monaco-editor/react', () => ({
  Editor: () => null,
  default: () => null,
}))

// ...and report the bundled Monaco as already loaded, so the editor mounts at
// once instead of importing monaco-editor into jsdom.
vi.mock('@/features/worksheet/monacoLoader', () => ({
  loadMonaco: () => Promise.resolve(),
  useMonacoReady: () => true,
}))

// ECharts draws on a canvas, which jsdom lacks. Every chart is a recorder,
// loaded before the first test so a chart draws as it mounts.
vi.mock('@/features/dashboards/charts/engine', async () => (await import('./charts')).fakeEngine)
beforeAll(() => loadEngine())
afterEach(() => {
  created.length = 0
})

// Radix menus rely on Pointer Capture + scrollIntoView, unimplemented in jsdom.
if (!Element.prototype.hasPointerCapture) {
  Element.prototype.hasPointerCapture = () => false
  Element.prototype.setPointerCapture = () => undefined
  Element.prototype.releasePointerCapture = () => undefined
}
if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = () => undefined
}

// ResizeObserver isn't implemented in jsdom; Radix ScrollArea uses it to track
// content size. A no-op stub is enough for tests.
if (!('ResizeObserver' in globalThis)) {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

// localStorage may be missing or incomplete in some jsdom workers
const store: Record<string, string> = {}
const localStorageMock: Storage = {
  getItem: (key) => store[key] ?? null,
  setItem: (key, value) => { store[key] = value },
  removeItem: (key) => { delete store[key] },
  clear: () => { Object.keys(store).forEach((k) => { delete store[k] }) },
  key: (index) => Object.keys(store)[index] ?? null,
  get length() { return Object.keys(store).length },
}
Object.defineProperty(window, 'localStorage', {
  value: localStorageMock,
  writable: true,
  configurable: true,
})

// clipboard API is not available in jsdom
Object.defineProperty(navigator, 'clipboard', {
  value: { writeText: vi.fn().mockResolvedValue(undefined) },
  writable: true,
  configurable: true,
})

// matchMedia not implemented in jsdom
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  configurable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})
