import type { Rect } from './types'

export const MAX_BASELINE_OFFSET = 500

export interface BaselineOffsetResult {
  offset: number
  matched: boolean
}

export function canvasTextBaselineShift(
  metrics: TextMetrics,
  fontSize: number,
  lineHeight: number
): number {
  const ascent = Number.isFinite(metrics.fontBoundingBoxAscent)
    ? metrics.fontBoundingBoxAscent
    : metrics.actualBoundingBoxAscent
  const descent = Number.isFinite(metrics.fontBoundingBoxDescent)
    ? metrics.fontBoundingBoxDescent
    : metrics.actualBoundingBoxDescent
  const shift = Number.isFinite(ascent) && Number.isFinite(descent)
    ? (ascent - descent) / 2 + fontSize * lineHeight / 2
    : fontSize * 0.8
  return Math.round(shift * 300 / 72)
}

function sharesTextLine(first: Rect, second: Rect): boolean {
  const overlap = Math.min(first.y1, second.y1) - Math.max(first.y0, second.y0)
  const shorterHeight = Math.min(first.y1 - first.y0, second.y1 - second.y0)
  return shorterHeight > 0 && overlap >= shorterHeight * 0.35
}

export function replacementAvailableWidth(
  rect: Rect,
  spans: readonly { rect: Rect }[]
): number {
  const width = Math.max(1, rect.x1 - rect.x0)
  const nextSpan = spans
    .map((span) => span.rect)
    .filter(
      (candidate) =>
        candidate.x0 >= rect.x1 - 1 && sharesTextLine(rect, candidate)
    )
    .sort((first, second) => first.x0 - second.x0)[0]

  if (!nextSpan) return width
  const safetyMargin = Math.max(1, (rect.y1 - rect.y0) * 0.05)
  return Math.max(width, nextSpan.x0 - rect.x0 - safetyMargin)
}

export function fitFontSizeToWidth(
  fontSize: number,
  availableWidth: number,
  measuredTextWidth: number
): number {
  if (
    !Number.isFinite(fontSize) ||
    fontSize <= 0 ||
    !Number.isFinite(availableWidth) ||
    availableWidth <= 0 ||
    !Number.isFinite(measuredTextWidth) ||
    measuredTextWidth <= 0
  ) {
    return Math.max(1, Math.round(fontSize) || 1)
  }

  const safeWidth = availableWidth * 0.92
  if (measuredTextWidth <= safeWidth) return Math.round(fontSize)
  return Math.max(1, Math.floor(fontSize * safeWidth / measuredTextWidth))
}

export function resolveBaselineOffset(
  baseline: number | null | undefined,
  overlayY: number,
  fontSize: number,
  baselineShift = fontSize * 0.8
): BaselineOffsetResult {
  if (baseline == null || !Number.isFinite(baseline)) {
    return { offset: 0, matched: false }
  }

  const offset = Math.round(baseline - Math.round(overlayY) - baselineShift)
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
