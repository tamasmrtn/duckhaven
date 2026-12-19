import { describe, it, expect } from 'vitest'
import { NEUTRAL, SERIES, contrast, legible, resolve, visible } from '@/components/charts/chartColors'

// These lock in properties that were established by running the palette
// validator (CVD separation, lightness bands, contrast against DuckHaven's own
// surfaces). The validator is not runnable from Vitest, so what is guarded here
// is that nobody edits a hex or reorders a slot without redoing that work.

const HEX = /^#[0-9a-f]{6}$/

describe('chart colors', () => {
  it('ships a separately chosen value for each mode', () => {
    // Dark is not an automatic flip of light — each column was validated against
    // its own surface.
    for (const color of SERIES) {
      expect(color.light).toMatch(HEX)
      expect(color.dark).toMatch(HEX)
    }
  })

  it('keeps the validated categorical order', () => {
    expect(SERIES.map((s) => s.light)).toEqual([
      '#2a78d6',
      '#eb6834',
      '#05a26f',
      '#bd7f03',
      '#d76c95',
      '#008300',
      '#4a3aa7',
      '#e34948',
    ])
  })

  it('keeps every slot at 3:1 or more against the chart surface in both modes', () => {
    // WCAG 2 contrast, against `--bg-surface` in styles/tokens.css. Aqua, yellow
    // and magenta once sat at 2.69, 2.07 and 2.57 on the light surface.
    const luminance = (hex: string) => {
      const [r, g, b] = [1, 3, 5].map((i) => {
        const c = parseInt(hex.slice(i, i + 2), 16) / 255
        return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
      })
      return 0.2126 * r + 0.7152 * g + 0.0722 * b
    }
    const contrast = (a: string, b: string) => {
      const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
      return (hi + 0.05) / (lo + 0.05)
    }
    // The neutral grey, for a series past the eighth, is held to the same floor.
    for (const slot of [...SERIES, NEUTRAL]) {
      expect(contrast(slot.light, '#f8fafc'), slot.light).toBeGreaterThanOrEqual(3)
      expect(contrast(slot.dark, '#111827'), slot.dark).toBeGreaterThanOrEqual(3)
    }
  })

  it('resolves by theme', () => {
    expect(resolve(SERIES[0], false)).toBe(SERIES[0].light)
    expect(resolve(SERIES[0], true)).toBe(SERIES[0].dark)
  })

  it('names a line in its own colour where that reads, and in a deeper shade where it does not', () => {
    // A mid blue reads on both surfaces as it is.
    expect(legible('#3671c6', false)).toBe('#3671c6')
    // A pale teal is 1.3:1 on the light surface: it deepens toward the ink
    // until it reads, and keeps its own hue rather than turning grey.
    const teal = legible('#27f4d2', false)
    expect(contrast(teal, '#f8fafc')).toBeGreaterThanOrEqual(4.5)
    expect(parseInt(teal.slice(3, 5), 16)).toBeGreaterThan(parseInt(teal.slice(1, 3), 16))
    // A dark navy lightens on the dark surface.
    expect(contrast(legible('#1e1e5a', true), '#111827')).toBeGreaterThanOrEqual(4.5)
    // Anything that is not a hex colour is left as it came.
    expect(legible('var(--x)', false)).toBe('var(--x)')
  })
})

describe('a colour a file chose', () => {
  const SURFACE = { light: '#f8fafc', dark: '#111827' }

  it('is kept where it already reads at 3:1 on the surface', () => {
    expect(visible('#2a78d6', false)).toBe('#2a78d6')
    expect(visible('#ea580c', true)).toBe('#ea580c')
  })

  it.each([
    ['navy on the dark surface', '#1e3a8a', true],
    ['pale yellow on the light surface', '#facc15', false],
  ])('reads at 3:1 once lifted, for %s', (_, color, dark) => {
    const lifted = visible(color, dark)
    expect(lifted).not.toBe(color)
    expect(contrast(lifted, dark ? SURFACE.dark : SURFACE.light)).toBeGreaterThanOrEqual(3)
  })

  it('is lifted less than text is, so a line keeps more of its own colour', () => {
    const color = '#facc15'
    expect(contrast(visible(color, false), SURFACE.light)).toBeLessThanOrEqual(
      contrast(legible(color, false), SURFACE.light),
    )
  })

  it('is left alone when it is not a #rrggbb colour', () => {
    expect(visible('rebeccapurple', true)).toBe('rebeccapurple')
  })
})
