import { useEffect, useRef, useState } from 'react'
import { Group, Layer, Rect, Stage, Text } from 'react-konva'
import type { PDFDocumentProxy, PDFPageProxy, RenderTask } from 'pdfjs-dist'
import type Konva from 'konva'
import { pdfFontAlias } from './pdfFont'
import { clampOverlayPosition } from './overlayGeometry'
import type { EditMode, PageDimensions, PageState, Rect as Box, TextBox } from './types'

interface PageProps {
  document: PDFDocumentProxy
  page: PageState
  zoom: number
  mode: EditMode
  placingText: boolean
  selectedSpan: number | null
  selectedOverlay: number | null
  fontRevision: number
  onSelectSpan: (index: number) => void
  onSelectOverlay: (index: number) => void
  onMoveOverlay: (index: number, x: number, y: number) => void
  onDraw: (box: Box) => void
  onPlaceText: (x: number, y: number) => void
  onDimensions: (dimensions: PageDimensions) => void
}

export function PdfPage({
  document,
  page,
  zoom,
  mode,
  placingText,
  selectedSpan,
  selectedOverlay,
  fontRevision,
  onSelectSpan,
  onSelectOverlay,
  onMoveOverlay,
  onDraw,
  onPlaceText,
  onDimensions
}: PageProps): React.JSX.Element {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const stageRef = useRef<Konva.Stage>(null)
  const startRef = useRef<{ x: number; y: number } | null>(null)
  const overlayDragStartRef = useRef<{
    x: number
    y: number
    overlayX: number
    overlayY: number
  } | null>(null)
  const [dimensions, setDimensions] = useState({ width: 0, height: 0 })
  const [pageGeometry, setPageGeometry] = useState({ rotation: 0, width: 0, height: 0 })
  const [draft, setDraft] = useState<Box | null>(null)
  const drawMode = mode === 'patch' || mode === 'redact'
  const scale = zoom * 72 / 300

  useEffect(() => {
    let active = true
    let pdfPage: PDFPageProxy | undefined
    let renderTask: RenderTask | undefined
    const canvas = canvasRef.current
    if (!canvas) return
    const targetCanvas = canvas

    async function render(): Promise<void> {
      try {
        pdfPage = await document.getPage(page.sourceIndex + 1)
        const rotation = ((pdfPage.rotate + page.rotation) % 360 + 360) % 360
        const viewport = pdfPage.getViewport({ scale: zoom, rotation })
        const size = { width: viewport.width, height: viewport.height }
        const unscaled = pdfPage.getViewport({ scale: 1, rotation })
        const unrotated = pdfPage.getViewport({ scale: 1, rotation: 0 })
        const nextDimensions = {
          ...size,
          pointsWidth: unscaled.width,
          pointsHeight: unscaled.height
        }
        setPageGeometry({ rotation, width: unrotated.width, height: unrotated.height })
        const ratio = Math.min(window.devicePixelRatio || 1, 2)
        const renderCanvas = window.document.createElement('canvas')
        renderCanvas.width = Math.ceil(viewport.width * ratio)
        renderCanvas.height = Math.ceil(viewport.height * ratio)
        targetCanvas.style.width = `${viewport.width}px`
        targetCanvas.style.height = `${viewport.height}px`
        const context = renderCanvas.getContext('2d')
        if (!context) throw new Error('This environment cannot render a PDF canvas.')
        const deviceViewport = pdfPage.getViewport({ scale: zoom * ratio, rotation })
        renderTask = pdfPage.render({ canvas: renderCanvas, canvasContext: context, viewport: deviceViewport })
        await renderTask.promise
        if (!active) return
        targetCanvas.width = renderCanvas.width
        targetCanvas.height = renderCanvas.height
        const displayContext = targetCanvas.getContext('2d')
        if (!displayContext) throw new Error('This environment cannot display a PDF canvas.')
        displayContext.drawImage(renderCanvas, 0, 0)
        setDimensions(size)
        onDimensions(nextDimensions)
      } catch (error) {
        if (active && !(error instanceof Error && error.name === 'RenderingCancelledException')) {
          console.error('PDF page render failed', error)
        }
      }
    }

    void render()
    return () => {
      active = false
      renderTask?.cancel()
      targetCanvas.width = 0
      targetCanvas.height = 0
    }
  }, [document, onDimensions, page.rotation, page.sourceIndex, zoom])

  function getCanvasPoint(event: MouseEvent | TouchEvent): { x: number; y: number } | null {
    const container = stageRef.current?.container()
    const bounds = container?.getBoundingClientRect()
    const pointer = 'touches' in event
      ? event.touches[0] ?? event.changedTouches[0]
      : event
    if (!bounds || !pointer || bounds.width <= 0 || bounds.height <= 0) return null
    const x = (pointer.clientX - bounds.left) * dimensions.width / bounds.width
    const y = (pointer.clientY - bounds.top) * dimensions.height / bounds.height
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null
    return {
      x: Math.max(0, Math.min(dimensions.width, x)),
      y: Math.max(0, Math.min(dimensions.height, y))
    }
  }

  function pointToCanonical(x: number, y: number): { x: number; y: number } | null {
    if (!zoom || pageGeometry.width <= 0 || pageGeometry.height <= 0) return null
    const viewX = x / zoom
    const viewY = y / zoom
    let pageX: number
    let pageY: number
    switch (pageGeometry.rotation) {
      case 90:
        pageX = viewY
        pageY = pageGeometry.height - viewX
        break
      case 180:
        pageX = pageGeometry.width - viewX
        pageY = pageGeometry.height - viewY
        break
      case 270:
        pageX = pageGeometry.width - viewY
        pageY = viewX
        break
      default:
        pageX = viewX
        pageY = viewY
    }
    const factor = 300 / 72
    return {
      x: Math.max(0, Math.min(pageGeometry.width * factor, pageX * factor)),
      y: Math.max(0, Math.min(pageGeometry.height * factor, pageY * factor))
    }
  }

  function findSpanAtPoint(x: number, y: number): number | null {
    const point = pointToCanonical(x, y)
    if (!point) return null
    const tolerance = Math.max(2, 5 / scale)
    let nearestIndex: number | null = null
    let nearestDistance = Number.POSITIVE_INFINITY
    let nearestArea = Number.POSITIVE_INFINITY
    page.spans.forEach((span, index) => {
      const { x0, y0, x1, y1 } = span.rect
      const dx = Math.max(x0 - point.x, 0, point.x - x1)
      const dy = Math.max(y0 - point.y, 0, point.y - y1)
      const distance = Math.hypot(dx, dy)
      const area = (x1 - x0) * (y1 - y0)
      if (
        distance <= tolerance &&
        (distance < nearestDistance || (distance === nearestDistance && area < nearestArea))
      ) {
        nearestIndex = index
        nearestDistance = distance
        nearestArea = area
      }
    })
    return nearestIndex
  }

  function pointerDown(event: MouseEvent | TouchEvent, target?: Konva.Node): void {
    const point = getCanvasPoint(event)
    if (!point) return
    if (target?.hasName('text-overlay')) return
    if (mode !== 'redact') {
      const spanIndex = findSpanAtPoint(point.x, point.y)
      if (spanIndex !== null) {
        onSelectSpan(spanIndex)
        return
      }
    }
    if (mode === 'text' && placingText) {
      const position = pointToCanonical(point.x, point.y)
      if (position) onPlaceText(position.x, position.y)
      return
    }
    if (!drawMode) return
    startRef.current = point
    setDraft({ x0: point.x, y0: point.y, x1: point.x, y1: point.y })
  }

  function pointerMove(event: MouseEvent | TouchEvent): void {
    if (!startRef.current) return
    const point = getCanvasPoint(event)
    if (!point) return
    setDraft({
      x0: Math.min(startRef.current.x, point.x),
      y0: Math.min(startRef.current.y, point.y),
      x1: Math.max(startRef.current.x, point.x),
      y1: Math.max(startRef.current.y, point.y)
    })
  }

  function pointerUp(event: MouseEvent | TouchEvent): void {
    if (!startRef.current) return
    const point = getCanvasPoint(event)
    const end = point ?? { x: draft?.x1 ?? 0, y: draft?.y1 ?? 0 }
    const left = Math.min(startRef.current.x, end.x)
    const top = Math.min(startRef.current.y, end.y)
    const right = Math.max(startRef.current.x, end.x)
    const bottom = Math.max(startRef.current.y, end.y)
    if (right - left > 4 && bottom - top > 4) {
      const corners = [
        pointToCanonical(left, top),
        pointToCanonical(right, top),
        pointToCanonical(left, bottom),
        pointToCanonical(right, bottom)
      ].filter((corner): corner is { x: number; y: number } => corner !== null)
      if (corners.length === 4) {
        onDraw({
          x0: Math.min(...corners.map((corner) => corner.x)),
          y0: Math.min(...corners.map((corner) => corner.y)),
          x1: Math.max(...corners.map((corner) => corner.x)),
          y1: Math.max(...corners.map((corner) => corner.y))
        })
      }
    }
    startRef.current = null
    setDraft(null)
  }

  const groupPosition = (() => {
    switch (pageGeometry.rotation) {
      case 90: return { x: pageGeometry.height * scale, y: 0 }
      case 180: return { x: pageGeometry.width * scale, y: pageGeometry.height * scale }
      case 270: return { x: 0, y: pageGeometry.width * scale }
      default: return { x: 0, y: 0 }
    }
  })()

  return (
    <div
      className="page-artboard"
      style={{ width: dimensions.width, height: dimensions.height }}
      data-testid="pdf-page-canvas"
    >
      <canvas ref={canvasRef} className="pdf-canvas" aria-label={`PDF page ${page.sourceIndex + 1}`} />
      {dimensions.width > 0 && (
        <Stage
          ref={stageRef}
          width={dimensions.width}
          height={dimensions.height}
          className={`page-overlay${drawMode || mode === 'text' ? ' page-overlay--active' : ''}`}
          onMouseDown={(event) => pointerDown(event.evt, event.target)}
          onMouseMove={(event) => pointerMove(event.evt)}
          onMouseUp={(event) => pointerUp(event.evt)}
          onMouseLeave={(event) => pointerUp(event.evt)}
          onTouchStart={(event) => pointerDown(event.evt, event.target)}
          onTouchMove={(event) => pointerMove(event.evt)}
          onTouchEnd={(event) => pointerUp(event.evt)}
        >
          <Layer>
            <Group
              x={groupPosition.x}
              y={groupPosition.y}
              rotation={pageGeometry.rotation}
            >
            {page.patches.map((box, index) => (
              <Rect
                key={`patch-${index}`}
                x={box.x0 * scale}
                y={box.y0 * scale}
                width={(box.x1 - box.x0) * scale}
                height={(box.y1 - box.y0) * scale}
                fill="#fff"
                listening={false}
              />
            ))}
            {page.textOverlays.map((overlay, index) => {
              const match = overlay.font_family === 'match'
                ? page.spans.reduce<TextBox | null>((nearest, span) => {
                    if (!nearest) return span
                    const distance = Math.hypot(
                      (span.rect.x0 + span.rect.x1) / 2 - overlay.x,
                      (span.rect.y0 + span.rect.y1) / 2 - overlay.y
                    )
                    const nearestDistance = Math.hypot(
                      (nearest.rect.x0 + nearest.rect.x1) / 2 - overlay.x,
                      (nearest.rect.y0 + nearest.rect.y1) / 2 - overlay.y
                    )
                    return distance < nearestDistance ? span : nearest
                  }, null)
                : null
              const matchedFamily = match?.font_family ?? 'serif'
              const selectedFamily = overlay.font_family === 'match' ? matchedFamily : overlay.font_family
              const hasBengali = /[\u0980-\u09ff]/.test(overlay.text)
              const family = selectedFamily === 'serif'
                ? hasBengali
                  ? '"Noto Serif Bengali", "Editor Noto Bengali", Georgia, serif'
                  : 'Georgia, serif'
                : selectedFamily === 'sans-serif'
                  ? hasBengali
                    ? '"Editor Noto Bengali", Arial, sans-serif'
                    : 'Arial, sans-serif'
                  : selectedFamily === 'monospace'
                    ? hasBengali
                      ? '"Editor Noto Bengali", Consolas, monospace'
                      : 'Consolas, monospace'
                    : selectedFamily === 'noto-sans-bengali'
                      ? '"Editor Noto Bengali", "Noto Sans Bengali", Arial, sans-serif'
                      : selectedFamily === 'noto-serif-bengali'
                        ? '"Noto Serif Bengali", "Editor Noto Bengali", Georgia, serif'
                        : selectedFamily
              const matchedPdfFont = overlay.font_name
                ? `"${pdfFontAlias(overlay.font_name)}", ${family}`
                : family
              const color = overlay.font_family === 'match' && match?.color
                ? match.color
                : overlay.color
              const bold = overlay.font_family === 'match' && match?.font_weight != null
                ? match.font_weight === 700
                : overlay.font_weight === 700
              const italic = overlay.font_family === 'match' && match?.italic != null
                ? match.italic
                : overlay.italic
              return (
              <Text
                key={`overlay-${index}-${fontRevision}`}
                name="text-overlay"
                x={(overlay.x + overlay.nudge_x) * scale}
                y={(overlay.y + overlay.baseline_offset + overlay.nudge_y) * scale}
                text={overlay.text}
                fontSize={Math.max(7, overlay.font_size * scale)}
                fontFamily={matchedPdfFont}
                fontStyle={`${bold ? 'bold ' : ''}${italic ? 'italic' : ''}`.trim() || 'normal'}
                fill={`rgb(${color[0]}, ${color[1]}, ${color[2]})`}
                rotation={overlay.rotation}
                align={overlay.align}
                lineHeight={overlay.line_height}
                stroke={selectedOverlay === index ? '#506beb' : undefined}
                strokeWidth={selectedOverlay === index ? 0.4 : 0}
                onClick={() => onSelectOverlay(index)}
                onTap={() => onSelectOverlay(index)}
                draggable={mode === 'text' && !placingText}
                onDragStart={(event) => {
                  const node = event.target
                  overlayDragStartRef.current = {
                    x: node.x(),
                    y: node.y(),
                    overlayX: overlay.x,
                    overlayY: overlay.y
                  }
                  onSelectOverlay(index)
                }}
                onDragEnd={(event) => {
                  const start = overlayDragStartRef.current
                  overlayDragStartRef.current = null
                  if (
                    !start ||
                    !scale ||
                    pageGeometry.width <= 0 ||
                    pageGeometry.height <= 0
                  ) return
                  const maxX = Math.ceil(pageGeometry.width * 300 / 72) - 1
                  const maxY = Math.ceil(pageGeometry.height * 300 / 72) - 1
                  const position = clampOverlayPosition(
                    start.overlayX + (event.target.x() - start.x) / scale,
                    start.overlayY + (event.target.y() - start.y) / scale,
                    maxX,
                    maxY
                  )
                  onMoveOverlay(index, position.x, position.y)
                }}
                listening={mode === 'text'}
              />
              )
            })}
            {page.redactions.map((box, index) => (
              <Rect
                key={`redaction-${index}`}
                x={box.x0 * scale}
                y={box.y0 * scale}
                width={(box.x1 - box.x0) * scale}
                height={(box.y1 - box.y0) * scale}
                fill="#171717"
                listening={false}
              />
            ))}
            {page.spans.map((span: TextBox, index) => (
              <Rect
                key={`span-${index}`}
                name="text-span"
                x={span.rect.x0 * scale}
                y={span.rect.y0 * scale}
                width={(span.rect.x1 - span.rect.x0) * scale}
                height={(span.rect.y1 - span.rect.y0) * scale}
                fill={index === selectedSpan ? 'rgba(80, 107, 235, .19)' : 'rgba(80, 107, 235, .035)'}
                stroke={index === selectedSpan ? '#506beb' : 'rgba(80, 107, 235, .34)'}
                strokeWidth={index === selectedSpan ? 1.5 : 0.8}
                hitStrokeWidth={8}
                onClick={() => onSelectSpan(index)}
                onTap={() => onSelectSpan(index)}
                listening={mode === 'view' || mode === 'text' || mode === 'patch'}
              />
            ))}
            </Group>
            {draft && (
              <Rect
                x={draft.x0}
                y={draft.y0}
                width={draft.x1 - draft.x0}
                height={draft.y1 - draft.y0}
                fill={mode === 'redact' ? 'rgba(20, 20, 20, .58)' : 'rgba(237, 177, 69, .3)'}
                stroke={mode === 'redact' ? '#171717' : '#c18b2d'}
                dash={[5, 4]}
                listening={false}
              />
            )}
          </Layer>
        </Stage>
      )}
    </div>
  )
}

interface ThumbnailProps {
  document: PDFDocumentProxy
  page: PageState
  selected: boolean
  onClick: () => void
}

export function PageThumbnail({ document, page, selected, onClick }: ThumbnailProps): React.JSX.Element {
  const buttonRef = useRef<HTMLButtonElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [visible, setVisible] = useState(false)

  useEffect(() => {
    const element = buttonRef.current
    if (!element || typeof IntersectionObserver === 'undefined') {
      setVisible(true)
      return
    }

    const observer = new IntersectionObserver(
      ([entry]) => setVisible(entry.isIntersecting),
      { rootMargin: '120px' }
    )
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (!visible) return
    let active = true
    let pdfPage: PDFPageProxy | undefined
    let task: RenderTask | undefined
    const canvas = canvasRef.current
    if (!canvas) return
    const targetCanvas = canvas

    async function renderThumbnail(): Promise<void> {
      try {
        pdfPage = await document.getPage(page.sourceIndex + 1)
        const rotation = (pdfPage.rotate + page.rotation) % 360
        const base = pdfPage.getViewport({ scale: 1, rotation })
        const scale = 116 / base.width
        const viewport = pdfPage.getViewport({ scale, rotation })
        targetCanvas.width = Math.ceil(viewport.width)
        targetCanvas.height = Math.ceil(viewport.height)
        const context = targetCanvas.getContext('2d')
        if (!context) return
        task = pdfPage.render({ canvas: targetCanvas, canvasContext: context, viewport })
        await task.promise
        if (!active) targetCanvas.width = 0
      } catch (error) {
        if (active && !(error instanceof Error && error.name === 'RenderingCancelledException')) {
          console.error('PDF thumbnail render failed', error)
        }
      }
    }

    void renderThumbnail()
    return () => {
      active = false
      task?.cancel()
      pdfPage?.cleanup()
      targetCanvas.width = 0
      targetCanvas.height = 0
    }
  }, [document, page.rotation, page.sourceIndex, visible])

  return (
    <button
      ref={buttonRef}
      className={`thumbnail-card${selected ? ' thumbnail-card--selected' : ''}`}
      onClick={onClick}
      aria-label={`Select page ${page.sourceIndex + 1}`}
    >
      <span className="thumbnail-paper">
        <canvas ref={canvasRef} />
        {(page.patches.length > 0 || page.textOverlays.length > 0 || page.redactions.length > 0) && (
          <span className="thumbnail-edited" aria-label="Page has edits" />
        )}
      </span>
      <span className="thumbnail-label">
        <span>Page {page.sourceIndex + 1}</span>
        {page.spans.length > 0 && <span className="thumbnail-ocr-dot" title="Text inspected" />}
      </span>
    </button>
  )
}
