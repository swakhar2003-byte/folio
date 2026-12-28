import { describe, expect, it } from 'vitest'
import {
  clampOverlayPosition,
  fitFontSizeToWidth,
  replacementAvailableWidth,
  resolveBaselineOffset
} from './overlayGeometry'

describe('overlay geometry', () => {
  it('uses nearby baselines and falls back when a detected baseline is too far away', () => {
    expect(resolveBaselineOffset(220, 200, 20)).toEqual({
      offset: 4,
      matched: true
    })
    expect(resolveBaselineOffset(1293, 0, 20)).toEqual({
      offset: 0,
      matched: false
    })
  })

  it('keeps dragged overlay anchors inside the page bounds', () => {
    expect(clampOverlayPosition(200, -426, 1000, 1500)).toEqual({
      x: 200,
      y: 0
    })
    expect(clampOverlayPosition(1200, 1600, 1000, 1500)).toEqual({
      x: 1000,
      y: 1500
    })
  })

  it('reserves space before the next word on the same line', () => {
    const selected = { x0: 10, y0: 10, x1: 40, y1: 20 }
    expect(
      replacementAvailableWidth(selected, [
        { rect: selected },
        { rect: { x0: 48, y0: 10, x1: 72, y1: 20 } },
        { rect: { x0: 12, y0: 32, x1: 28, y1: 42 } }
      ])
    ).toBe(37)
    expect(replacementAvailableWidth(selected, [{ rect: selected }])).toBe(30)
  })

  it('reduces replacement font size to fit and preserves size when it already fits', () => {
    expect(fitFontSizeToWidth(20, 30, 40)).toBe(13)
    expect(fitFontSizeToWidth(20, 30, 20)).toBe(20)
  })
})
