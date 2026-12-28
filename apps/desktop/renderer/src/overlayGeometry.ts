export const MAX_BASELINE_OFFSET = 500

export interface BaselineOffsetResult {
  offset: number
  matched: boolean
}

export function resolveBaselineOffset(
  baseline: number | null | undefined,
  overlayY: number,
  fontSize: number
): BaselineOffsetResult {
  if (baseline == null || !Number.isFinite(baseline)) {
    return { offset: 0, matched: false }
  }

  const offset = Math.round(baseline - Math.round(overlayY) - fontSize * 0.8)
  if (!Number.isFinite(offset) || Math.abs(offset) > MAX_BASELINE_OFFSET) {
    return { offset: 0, matched: false }
  }

  return { offset, matched: true }
}

export function clampOverlayPosition(
  x: number,
  y: number,
  maxX: number,
  maxY: number
): { x: number; y: number } {
  return {
    x: Math.max(0, Math.min(Math.round(x), maxX)),
    y: Math.max(0, Math.min(Math.round(y), maxY))
  }
}
