import { describe, expect, it } from 'vitest'
import { clampOverlayPosition, resolveBaselineOffset } from './overlayGeometry'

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
})
