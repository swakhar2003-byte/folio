import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, DragEvent } from 'react'
import type { PDFDocumentProxy, PDFDocumentLoadingTask } from 'pdfjs-dist'
import {
  ApiError,
  addPageNumbers,
  compressPdf,
  cropPdf,
  deletePages,
  downloadJob,
  downloadOcrJob,
  extractPages,
  getCapabilities,
  getFontOptions,
  getPdfFont,
  healthCheck,
  htmlToPdf,
  officeToPdf,
  inspectText,
  imagesToPdf,
  loadBengaliFont,
  mergePdfs,
  pollJob,
  redactPdf,
  reorderPages,
  rotatePages,
  saveDownload,
  splitPdf,
  startOcrJob,
  startScanExport,
  pdfToImages,
  pdfToText,
  protectPdf,
  unlockPdf,
  watermarkPdf
} from '../api'
import type { ServiceCapabilities } from '../api'
import { pdfjs } from '../pdfjs'
import { pdfFontAlias } from '../pdfFont'
import { PageThumbnail, PdfPage } from '../PdfPage'
import {
  canvasTextBaselineShift,
  fitFontSizeToWidth,
  MAX_BASELINE_OFFSET,
  replacementAvailableWidth,
  resolveBaselineOffset
} from '../overlayGeometry'
import type {
  EditMode,
  OCRPageResult,
  PageDimensions,
  PageState,
  Rect,
  TextBox,
  TextOverlay
} from '../types'
import type { FontOption } from '../api'

interface DocumentSession {
  file: File
  pages: PageState[]
}

interface IconProps {
  name: string
  size?: number
}

const iconPaths: Record<string, string> = {
  arrowLeft: 'M15 18l-6-6 6-6',
  arrowRight: 'M9 18l6-6-6-6',
  check: 'M5 12l4 4L19 6',
  chevronDown: 'M6 9l6 6 6-6',
  close: 'M18 6L6 18M6 6l12 12',
  download: 'M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3',
  file: 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M8 13h8M8 17h8',
  fit: 'M8 3H5a2 2 0 0 0-2 2v3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M3 16v3a2 2 0 0 0 2 2h3',
  image: 'M4 4h16v16H4zM8.5 10a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3zM20 15l-5-5L5 20',
  merge: 'M7 3v6a3 3 0 0 0 3 3h4a3 3 0 0 1 3 3v6M7 3l-3 3m3-3 3 3M17 21l-3-3m3 3 3-3',
  minus: 'M5 12h14',
  more: 'M12 5h.01M12 12h.01M12 19h.01',
  plus: 'M12 5v14M5 12h14',
  redo: 'M3 10v6h6M21 14a8 8 0 0 0-14-5L3 13',
  rotate: 'M3 12a9 9 0 1 0 2.64-6.36L3 8M3 3v5h5',
  scan: 'M4 7V5a1 1 0 0 1 1-1h2M17 4h2a1 1 0 0 1 1 1v2M20 17v2a1 1 0 0 1-1 1h-2M7 20H5a1 1 0 0 1-1-1v-2M7 12h10M12 7v10',
  search: 'M11 19a8 8 0 1 1 0-16 8 8 0 0 1 0 16zM21 21l-4.35-4.35',
  shield: 'M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11zM9 12l2 2 4-4',
  undo: 'M3 10v6h6M3 13l4-4a8 8 0 0 1 14 5',
  upload: 'M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12',
  wand: 'M15 4V2m0 16v-2m8-5h-2M4 12H2m15.66-6.34-1.42 1.42M6.76 17.24l-1.42 1.42m12.32 0-1.42-1.42M6.76 6.76 5.34 5.34M12 8l-1.5 3.5L7 13l3.5 1.5L12 18l1.5-3.5L17 13l-3.5-1.5z',
  zoom: 'M11 5v14M5 11h12M21 21l-4.35-4.35'
}

function Icon({ name, size = 17 }: IconProps): React.JSX.Element {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={iconPaths[name] ?? iconPaths.file} />
    </svg>
  )
}

function createPages(count: number): PageState[] {
  return Array.from({ length: count }, (_, sourceIndex) => ({
    id: `${Date.now()}-${sourceIndex}-${Math.random().toString(36).slice(2, 7)}`,
    sourceIndex,
    rotation: 0,
    spans: [],
    patches: [],
    redactions: [],
    textOverlays: [],
    ocrReady: false
  }))
}

function friendlyError(error: unknown): string {
  if (error instanceof ApiError) return error.message
  if (error instanceof Error) return error.message
  return 'The operation failed. Please try again.'
}

function toCanonicalBox(rect: [number, number, number, number]): Rect {
  const factor = 300 / 72
  return {
    x0: rect[0] * factor,
    y0: rect[1] * factor,
    x1: rect[2] * factor,
    y1: rect[3] * factor
  }
}

function normalizeText(text: string): string {
  return text.replace(/\s+/g, ' ').trim()
}

function hexToRgb(value: string): [number, number, number] {
  const hex = value.replace(/^#/, '')
  if (!/^[\da-f]{6}$/i.test(hex)) return [30, 34, 39]
  return [
    Number.parseInt(hex.slice(0, 2), 16),
    Number.parseInt(hex.slice(2, 4), 16),
    Number.parseInt(hex.slice(4, 6), 16)
  ]
}

function rgbToHex(color: [number, number, number]): string {
  return `#${color.map((channel) => Math.max(0, Math.min(255, channel)).toString(16).padStart(2, '0')).join('')}`
}

export function App(): React.JSX.Element {
  const [file, setFile] = useState<File | null>(null)
  const [pdfSession, setPdfSession] = useState<{ file: File; document: PDFDocumentProxy } | null>(null)
  const [pages, setPages] = useState<PageState[]>([])
  const [selectedPage, setSelectedPage] = useState(0)
  const [selectedSpan, setSelectedSpan] = useState<number | null>(null)
  const [spanSearch, setSpanSearch] = useState('')
  const [mode, setMode] = useState<EditMode>('view')
  const [zoom, setZoom] = useState(0.82)
  const [dimensions, setDimensions] = useState<PageDimensions | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState('')
  const [progress, setProgress] = useState(0)
  const [serviceOnline, setServiceOnline] = useState(false)
  const [capabilities, setCapabilities] = useState<ServiceCapabilities | null>(null)
  const [latestExport, setLatestExport] = useState<File | null>(null)
  const [correctedText, setCorrectedText] = useState('')
  const [overlayText, setOverlayText] = useState('')
  const [overlayFontSize, setOverlayFontSize] = useState(20)
  const [overlayFontFamily, setOverlayFontFamily] = useState('match')
  const [overlayBold, setOverlayBold] = useState(false)
  const [overlayItalic, setOverlayItalic] = useState(false)
  const [overlayColor, setOverlayColor] = useState('#1e2227')
  const [fontRevision, setFontRevision] = useState(0)
  const [selectedOverlay, setSelectedOverlay] = useState<number | null>(null)
  const [fontOptions, setFontOptions] = useState<FontOption[]>([
    { id: 'match', label: 'Match surrounding', family: 'serif', available: true },
    { id: 'serif', label: 'Serif', family: 'serif', available: true },
    { id: 'sans-serif', label: 'Sans serif', family: 'sans-serif', available: true },
    { id: 'monospace', label: 'Monospace', family: 'monospace', available: true },
    { id: 'noto-sans-bengali', label: 'Noto Sans Bengali', family: 'sans-serif', available: true }
  ])
  const [placingText, setPlacingText] = useState(false)
  const [draggedPage, setDraggedPage] = useState<number | null>(null)
  const [past, setPast] = useState<DocumentSession[]>([])
  const [future, setFuture] = useState<DocumentSession[]>([])
  const openInputRef = useRef<HTMLInputElement>(null)
  const mergeInputRef = useRef<HTMLInputElement>(null)
  const imageInputRef = useRef<HTMLInputElement>(null)
  const unlockInputRef = useRef<HTMLInputElement>(null)
  const officeInputRef = useRef<HTMLInputElement>(null)
  const htmlInputRef = useRef<HTMLInputElement>(null)
  const pollAbortRef = useRef<AbortController | null>(null)
  const pendingPagesRef = useRef<{ file: File; pages: PageState[] } | null>(null)
  const loadedPdfFontsRef = useRef(new Map<string, FontFace>())
  const page = pages[selectedPage]
  const matchingSpans = (page?.spans ?? [])
    .map((span, index) => ({ span, index }))
    .filter(({ span }) => span.text.toLowerCase().includes(spanSearch.trim().toLowerCase()))
  const visibleSpans = matchingSpans.slice(0, 60)
  const document = pdfSession?.file === file ? pdfSession.document : null
  const hasLocalEdits = pages.some(
    (item) =>
      item.patches.length > 0 ||
      item.redactions.length > 0 ||
      item.textOverlays.length > 0
  )

  const onDimensions = useCallback((next: PageDimensions) => {
    setDimensions(next)
  }, [])

  useEffect(() => {
    let active = true
    let task: PDFDocumentLoadingTask | undefined
    setPdfSession(null)
    setSelectedPage(0)
    setSelectedSpan(null)
    setSelectedOverlay(null)
    setDimensions(null)
    setPages([])

    if (!file) {
      return
    }

    const loading = async (): Promise<void> => {
      try {
        const bytes = new Uint8Array(await file.arrayBuffer())
        if (!active) return
        task = pdfjs.getDocument({ data: bytes })
        const loaded = await task.promise
        if (!active) {
          await task.destroy()
          return
        }
        setPdfSession({ file, document: loaded })
        const restored = pendingPagesRef.current?.file === file ? pendingPagesRef.current.pages : null
        pendingPagesRef.current = null
        setPages(restored ?? createPages(loaded.numPages))
        setNotice(`${loaded.numPages} pages ready to edit.`)
        setLatestExport(null)
      } catch (loadError) {
        if (active) {
          setError(`Could not open this PDF. ${friendlyError(loadError)}`)
          setFile(null)
        }
      }
    }
    void loading()
    return () => {
      active = false
      task?.destroy()
      if (pdfSession?.file === file) void task?.destroy()
    }
    // pdfSession is deliberately excluded: the task owns the document lifecycle.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [file])

  useEffect(() => {
    let active = true
    void healthCheck()
      .then(() => {
        if (active) setServiceOnline(true)
      })
      .catch(() => {
        if (active) setServiceOnline(false)
      })
    void getFontOptions()
      .then((options) => {
        if (active && options.length) setFontOptions(options)
      })
    void getCapabilities()
      .then((value) => {
        if (active) setCapabilities(value)
      })
      .catch(() => {
        if (active) setCapabilities(null)
      })
      .catch(() => {
        if (active) setNotice('Font catalog is unavailable; using the built-in font choices.')
      })
    void loadBengaliFont().catch(() => {
      if (active) setNotice('Bengali preview font could not be loaded from the document service.')
    })
    return () => {
      active = false
    }
  }, [])

  useEffect(() => () => pollAbortRef.current?.abort(), [])

  useEffect(() => {
    const loadedFonts = loadedPdfFontsRef.current
    return () => {
      for (const font of loadedFonts.values()) window.document.fonts.delete(font)
      loadedFonts.clear()
    }
  }, [file])

  useEffect(() => {
    if (mode !== 'text' || selectedOverlay === null || !page?.textOverlays[selectedOverlay]) return
    const handleArrowNudge = (event: KeyboardEvent): void => {
      if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return
      const target = event.target
      if (
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement ||
        (target instanceof HTMLElement && target.isContentEditable)
      ) return
      event.preventDefault()
      const delta = event.shiftKey ? 5 : 1
      const overlay = page.textOverlays[selectedOverlay]
      const changes: Partial<TextOverlay> =
        event.key === 'ArrowLeft' ? { nudge_x: overlay.nudge_x - delta }
          : event.key === 'ArrowRight' ? { nudge_x: overlay.nudge_x + delta }
            : event.key === 'ArrowUp' ? { nudge_y: overlay.nudge_y - delta }
              : { nudge_y: overlay.nudge_y + delta }
      updateOverlay(selectedOverlay, changes)
    }
    window.addEventListener('keydown', handleArrowNudge)
    return () => window.removeEventListener('keydown', handleArrowNudge)
  }, [mode, page, selectedOverlay])

  useEffect(() => {
    if (!page || !file || !serviceOnline || page.spans.length > 0 || busy) return
    let active = true
    void inspectText(file, page.sourceIndex)
      .then((spans) => {
        if (!active || spans.length === 0) return
        setPages((current) =>
          current.map((item, index) =>
            index === selectedPage
              ? {
                  ...item,
                  spans: spans.map((span) => ({
                    text: span.text,
                    rect: toCanonicalBox(span.rect),
                    font: span.font,
                    font_family: span.font_family,
                    font_size: span.font_size * 300 / 72,
                    font_weight: span.font_weight,
                    italic: span.italic,
                    color: span.color,
                    baseline: span.baseline === undefined ? undefined : span.baseline * 300 / 72,
                    source: 'pdf' as const
                  })),
                  ocrReady: true
                }
              : item
          )
        )
      })
      .catch(() => {
        // Text inspection is progressive; explicit operations surface their errors.
      })
    return () => {
      active = false
    }
  }, [busy, file, page, selectedPage, serviceOnline])

  const perform = useCallback(
    async (label: string, operation: () => Promise<void>): Promise<void> => {
      if (busy) return
      setError('')
      setNotice('')
      setBusy(label)
      setProgress(0)
      try {
        await operation()
      } catch (operationError) {
        if (!(operationError instanceof DOMException && operationError.name === 'AbortError')) {
          setError(friendlyError(operationError))
        }
      } finally {
        setBusy('')
        setProgress(0)
      }
    },
    [busy]
  )

  function rememberCurrent(): void {
    if (!file) return
    setPast((items) => [...items.slice(-39), { file, pages: structuredClone(pages) }])
    setFuture([])
  }

  function setDocumentFile(nextFile: File, nextPages?: PageState[]): void {
    pendingPagesRef.current = nextPages ? { file: nextFile, pages: nextPages } : null
    setFile(nextFile)
    setLatestExport(null)
    setSelectedSpan(null)
    setSelectedOverlay(null)
    setError('')
  }

  function updatePage(mutator: (current: PageState) => PageState): void {
    if (!page) return
    rememberCurrent()
    setPages((current) =>
      current.map((item, index) => (index === selectedPage ? mutator(item) : item))
    )
  }

  function handleOpen(event: ChangeEvent<HTMLInputElement>): void {
    const selected = event.currentTarget.files?.[0]
    event.currentTarget.value = ''
    if (!selected) return
    if (selected.type !== 'application/pdf' && !selected.name.toLowerCase().endsWith('.pdf')) {
      setError('Choose a PDF file to open.')
      return
    }
    setNotice('')
    setError('')
    pendingPagesRef.current = null
    setPast([])
    setFuture([])
    setSelectedOverlay(null)
    setFile(selected)
  }

  async function handleMerge(event: ChangeEvent<HTMLInputElement>): Promise<void> {
    const extras = Array.from(event.currentTarget.files ?? [])
    event.currentTarget.value = ''
    if (!file || extras.length === 0) return
    await perform('Merging documents', async () => {
      rememberCurrent()
      const merged = await mergePdfs([file, ...extras])
      setDocumentFile(merged)
      setNotice(`Merged ${extras.length + 1} PDFs.`)
    })
  }

  async function exportOperation(
    label: string,
    operation: () => Promise<File>
  ): Promise<void> {
    await perform(label, async () => {
      const output = await operation()
      setLatestExport(output)
      const saved = await saveDownload(output)
      setNotice(saved ? `${output.name} saved.` : 'Save cancelled.')
    })
  }

  async function handleImagesToPdf(event: ChangeEvent<HTMLInputElement>): Promise<void> {
    const images = Array.from(event.currentTarget.files ?? [])
    event.currentTarget.value = ''
    if (!images.length) return
    await exportOperation('Converting images to PDF', () => imagesToPdf(images))
  }

  async function handleUnlockFile(event: ChangeEvent<HTMLInputElement>): Promise<void> {
    const selected = event.currentTarget.files?.[0]
    event.currentTarget.value = ''
    if (!selected) return
    const password = window.prompt(`Password for ${selected.name}`)
    if (password === null) return
    await exportOperation('Unlocking PDF', () => unlockPdf(selected, password))
  }

  async function handleOfficeConversion(event: ChangeEvent<HTMLInputElement>): Promise<void> {
    const selected = event.currentTarget.files?.[0]
    event.currentTarget.value = ''
    if (selected) await exportOperation('Converting Office document', () => officeToPdf(selected))
  }

  async function handleHtmlConversion(event: ChangeEvent<HTMLInputElement>): Promise<void> {
    const selected = event.currentTarget.files?.[0]
    event.currentTarget.value = ''
    if (selected) await exportOperation('Converting HTML document', () => htmlToPdf(selected))
  }

  async function splitDocument(): Promise<void> {
    if (!file) return
    const raw = window.prompt(
      'Enter page ranges (1-based), separated by commas; for example: 1-3, 5.',
      `1-${pages.length}`
    )
    if (raw === null) return
    const ranges: Array<{ start: number; end: number }> = []
    for (const part of raw.split(',')) {
      const match = part.trim().match(/^(\d+)(?:\s*-\s*(\d+))?$/)
      if (!match) {
        setError('Enter page ranges such as 1-3, 5.')
        return
      }
      const start = Number(match[1]) - 1
      const end = Number(match[2] ?? match[1]) - 1
      if (start < 0 || end < start || end >= pages.length) {
        setError(`Page ranges must be between 1 and ${pages.length}.`)
        return
      }
      ranges.push({ start, end })
    }
    if (!ranges.length) return
    await exportOperation('Splitting PDF', () => splitPdf(file, ranges))
  }

  async function cropSelectedPage(): Promise<void> {
    if (!file || !page) return
    const raw = window.prompt('Crop rectangle in PDF points: x0,y0,x1,y1')
    if (raw === null) return
    const values = raw.split(',').map((value) => Number(value.trim()))
    if (values.length !== 4 || values.some((value) => !Number.isFinite(value))) {
      setError('Enter four numeric crop coordinates in PDF points.')
      return
    }
    await exportOperation('Cropping page', () =>
      cropPdf(file, [{
        page: page.sourceIndex,
        rect: { x0: values[0], y0: values[1], x1: values[2], y1: values[3] }
      }])
    )
  }

  async function protectCurrentPdf(): Promise<void> {
    if (!file) return
    const password = window.prompt('Choose a password for the protected PDF')
    if (password === null) return
    if (!password) {
      setError('Enter a non-empty password.')
      return
    }
    await exportOperation('Protecting PDF', () => protectPdf(file, password))
  }

  async function watermarkCurrentPdf(): Promise<void> {
    if (!file) return
    const text = window.prompt('Watermark text')
    if (!text?.trim()) return
    await exportOperation('Adding watermark', () => watermarkPdf(file, text.trim()))
  }

  async function numberCurrentPages(): Promise<void> {
    if (!file) return
    const input = window.prompt('First page number', '1')
    if (input === null) return
    const start = Number(input)
    if (!Number.isInteger(start) || start < 1) {
      setError('Page numbering must start with a positive whole number.')
      return
    }
    await exportOperation('Adding page numbers', () => addPageNumbers(file, start))
  }

  async function rotateSelected(): Promise<void> {
    await rotatePageAt(selectedPage)
  }

  async function deleteSelected(): Promise<void> {
    if (!file || !page) return
    if (pages.length === 1) {
      setError('A PDF must contain at least one page.')
      return
    }
    await perform('Removing page', async () => {
      rememberCurrent()
      const deleted = await deletePages(file, [page.sourceIndex])
      const next = pages
        .filter((_, index) => index !== selectedPage)
        .map((item, index) => ({ ...item, sourceIndex: index }))
      setDocumentFile(deleted, next)
      setSelectedPage(Math.max(0, Math.min(selectedPage, next.length - 1)))
      setNotice('Page removed.')
    })
  }

  async function reorderFromDrop(targetIndex: number): Promise<void> {
    if (!file || draggedPage === null || draggedPage === targetIndex) {
      setDraggedPage(null)
      return
    }
    const reordered = [...pages]
    const [moved] = reordered.splice(draggedPage, 1)
    reordered.splice(targetIndex, 0, moved)
    setDraggedPage(null)
    await perform('Reordering pages', async () => {
      rememberCurrent()
      const updatedFile = await reorderPages(file, reordered.map((item) => item.sourceIndex))
      const normalized = reordered.map((item, index) => ({ ...item, sourceIndex: index }))
      setDocumentFile(updatedFile, normalized)
      const selectedId = pages[selectedPage]?.id
      setSelectedPage(Math.max(0, normalized.findIndex((item) => item.id === selectedId)))
      setNotice('Page order updated.')
    })
  }

  async function inspectSelectedPage(returnToMode: EditMode = mode === 'patch' ? 'patch' : 'text'): Promise<void> {
    if (!file || !page) return
    await perform('Inspecting page', async () => {
      const digital = await inspectText(file, page.sourceIndex)
      if (digital.length > 0) {
        rememberCurrent()
        setPages((current) =>
          current.map((item, index) =>
            index === selectedPage
              ? {
                  ...item,
                  spans: digital.map((span) => ({
                    text: span.text,
                    rect: toCanonicalBox(span.rect),
                    font: span.font,
                    font_family: span.font_family,
                    font_size: span.font_size * 300 / 72,
                    font_weight: span.font_weight,
                    italic: span.italic,
                    color: span.color,
                    baseline: span.baseline === undefined ? undefined : span.baseline * 300 / 72,
                    source: 'pdf' as const
                  })),
                  ocrReady: true
                }
              : item
          )
        )
        setNotice(`${digital.length} text regions found on this page.`)
        setMode(returnToMode)
        return
      }

      const controller = new AbortController()
      pollAbortRef.current = controller
      const jobId = await startOcrJob(file, page.sourceIndex, controller.signal)
      await pollJob(jobId, setProgress, controller.signal)
      const result = await downloadOcrJob(jobId, controller.signal)
      const recognized: OCRPageResult | undefined = result.find(
        (item) => item.page === page.sourceIndex
      )
      if (!recognized) throw new Error('OCR returned no result for this page.')
      rememberCurrent()
      setPages((current) =>
        current.map((item, index) =>
          index === selectedPage
            ? {
                ...item,
                spans: recognized.spans.map((span) => ({ ...span, source: 'ocr' as const })),
                ocrReady: true
              }
            : item
        )
      )
      setMode(returnToMode)
      setNotice(`${recognized.spans.length} OCR text regions found.`)
    })
  }

  async function beginTextPlacement(): Promise<void> {
    if (!file || !page) return
    if (page.spans.length > 0) {
      setMode('text')
      setPlacingText(true)
      return
    }
    await perform('Detecting nearby text style', async () => {
      const digital = await inspectText(file, page.sourceIndex)
      if (digital.length > 0) {
        const spans: TextBox[] = digital.map((span) => ({
          text: span.text,
          rect: toCanonicalBox(span.rect),
          font: span.font,
          font_family: span.font_family,
          font_size: span.font_size * 300 / 72,
          font_weight: span.font_weight,
          italic: span.italic,
          color: span.color,
          baseline: span.baseline === undefined ? undefined : span.baseline * 300 / 72,
          source: 'pdf'
        }))
        setPages((current) =>
          current.map((item, index) =>
            index === selectedPage ? { ...item, spans, ocrReady: true } : item
          )
        )
        setNotice('Nearby PDF text style detected.')
      } else {
        const controller = new AbortController()
        pollAbortRef.current?.abort()
        pollAbortRef.current = controller
        const jobId = await startOcrJob(file, page.sourceIndex, controller.signal)
        await pollJob(jobId, setProgress, controller.signal)
        const results = await downloadOcrJob(jobId, controller.signal)
        const recognized = results.find((result) => result.page === page.sourceIndex)
        if (!recognized) throw new Error('OCR returned no result for this page.')
        setPages((current) =>
          current.map((item, index) =>
            index === selectedPage
              ? {
                  ...item,
                  spans: recognized.spans.map((span) => ({ ...span, source: 'ocr' as const })),
                  ocrReady: true
                }
              : item
          )
        )
        setNotice(
          recognized.spans.length
            ? 'Nearby scan text style sampled from OCR.'
            : 'No nearby text was detected; using the selected font defaults.'
        )
      }
      setSelectedSpan(null)
      setMode('text')
      setPlacingText(true)
    })
  }

  function saveSpanText(replacement: string): void {
    if (selectedSpan === null || !page) return
    const span = page.spans[selectedSpan]
    if (!span) return
    const text = replacement.trim()
    if (text === span.text.trim()) {
      setNotice('There are no text changes to save.')
      return
    }
    const { x0, y0, x1, y1 } = span.rect
    const padding = 2
    const patch: Rect = {
      x0: Math.max(0, x0 - padding),
      y0: Math.max(0, y0 - padding),
      x1: x1 + padding,
      y1: y1 + padding
    }
    const x = Math.max(0, Math.round(x0))
    const y = Math.max(0, Math.round(y0))
    const originalFontSize = Math.max(1, Math.round(span.font_size ?? y1 - y0))
    let fontSize = originalFontSize
    let maxWidth: number | undefined
    let baselineShift = fontSize * 0.8
    if (text) {
      const measureCanvas = window.document.createElement('canvas')
      const measureContext = measureCanvas.getContext('2d')
      if (!measureContext) {
        setError('This browser cannot measure replacement text safely.')
        return
      }
      const family = span.font
        ? `"${pdfFontAlias(span.font)}", ${span.font_family ?? 'serif'}`
        : span.font_family ?? 'serif'
      measureContext.font = `${span.italic ? 'italic ' : ''}${span.font_weight === 700 ? '700' : '400'} ${originalFontSize * 72 / 300}px ${family}`
      maxWidth = replacementAvailableWidth(span.rect, page.spans)
      const measuredWidth = measureContext.measureText(text).width * 300 / 72
      fontSize = fitFontSizeToWidth(originalFontSize, maxWidth, measuredWidth)
      measureContext.font = `${span.italic ? 'italic ' : ''}${span.font_weight === 700 ? '700' : '400'} ${fontSize * 72 / 300}px ${family}`
      baselineShift = canvasTextBaselineShift(
        measureContext.measureText('M'),
        fontSize * 72 / 300,
        1.3
      )
    }
    const baseline = resolveBaselineOffset(span.baseline, y, fontSize, baselineShift)
    const overlay: TextOverlay | null = text
      ? {
          text,
          x,
          y,
          font_size: fontSize,
          color: span.color ?? [30, 34, 39],
          font_family: span.font_family ?? 'serif',
          font_name: span.font ?? null,
          font_weight: span.font_weight ?? 400,
          italic: span.italic ?? false,
          rotation: 0,
          baseline_offset: baseline.offset,
          baseline_position: Math.round(y + baselineShift),
          max_width: Math.round(maxWidth ?? 1),
          nudge_x: 0,
          nudge_y: 0,
          align: 'left',
          line_height: 1.3
        }
      : null
    updatePage((current) => ({
      ...current,
      spans: current.spans.map((span, index) =>
        index === selectedSpan ? { ...span, text } : span
      ),
      patches: [...current.patches, patch],
      textOverlays: [
        ...current.textOverlays.filter(
          (item) => item.x !== x || item.y !== y || item.text !== span.text
        ),
        ...(overlay ? [overlay] : [])
      ]
    }))
    setCorrectedText(text)
    setNotice(
      `${text ? 'Text correction queued; export the PDF to apply it.' : 'Text removal queued; export the PDF to apply it.'}${
        text && fontSize < originalFontSize
          ? ' Replacement text was reduced slightly to fit before the following text.'
          : ''
      }${
        text && span.baseline != null && !baseline.matched
          ? ' Nearby baseline could not be matched; default alignment will be used.'
          : ''
      }`
    )
  }

  function applyTextCorrection(): void {
    saveSpanText(correctedText)
  }

  function placeText(x: number, y: number): void {
    const text = overlayText.trim()
    if (!text || !page) {
      setError('Enter the Bengali or English text before placing it.')
      return
    }
    const newIndex = page.textOverlays.length
    const fontSize = Math.round(overlayFontSize * 300 / 72)
    const nearestSpan = page.spans.reduce<typeof page.spans[number] | null>((nearest, span) => {
      if (!nearest) return span
      const currentDistance = Math.hypot(
        (span.rect.x0 + span.rect.x1) / 2 - x,
        (span.rect.y0 + span.rect.y1) / 2 - y
      )
      const nearestDistance = Math.hypot(
        (nearest.rect.x0 + nearest.rect.x1) / 2 - x,
        (nearest.rect.y0 + nearest.rect.y1) / 2 - y
      )
      return currentDistance < nearestDistance ? span : nearest
    }, null)
    const baseline = resolveBaselineOffset(
      overlayFontFamily === 'match' ? nearestSpan?.baseline : undefined,
      y,
      fontSize
    )
    updatePage((current) => ({
      ...current,
      textOverlays: [
        ...current.textOverlays,
        {
          text,
          x: Math.round(x),
          y: Math.round(y),
          font_size: fontSize,
          color: hexToRgb(overlayColor),
          font_family: overlayFontFamily,
          font_weight: overlayBold ? 700 : 400,
          italic: overlayItalic,
          rotation: 0,
          baseline_offset: baseline.offset,
          nudge_x: 0,
          nudge_y: 0,
          align: 'left',
          line_height: 1.3
        }
      ]
    }))
    setSelectedOverlay(newIndex)
    setPlacingText(false)
    setNotice(
      `Text placed. Export the PDF to render it permanently.${
        overlayFontFamily === 'match' &&
        nearestSpan?.baseline != null &&
        !baseline.matched
          ? ' Nearby baseline could not be matched; default alignment will be used.'
          : ''
      }`
    )
  }

  function updateOverlay(index: number, changes: Partial<TextOverlay>): void {
    if (
      changes.baseline_offset !== undefined &&
      (!Number.isFinite(changes.baseline_offset) ||
        Math.abs(changes.baseline_offset) > MAX_BASELINE_OFFSET)
    ) {
      setError(`Baseline offset must be between -${MAX_BASELINE_OFFSET} and ${MAX_BASELINE_OFFSET} px.`)
      return
    }
    const overlay = page?.textOverlays[index]
    if (
      overlay?.baseline_position !== undefined &&
      (changes.font_size !== undefined ||
        changes.line_height !== undefined ||
        changes.font_family !== undefined ||
        changes.font_weight !== undefined ||
        changes.italic !== undefined)
    ) {
      const measureContext = window.document.createElement('canvas').getContext('2d')
      if (!measureContext) {
        setError('This browser cannot measure overlay font metrics safely.')
        return
      }
      const next = { ...overlay, ...changes }
      const family = next.font_name
        ? `"${pdfFontAlias(next.font_name)}", ${next.font_family}`
        : next.font_family
      measureContext.font = `${next.italic ? 'italic ' : ''}${next.font_weight === 700 ? '700' : '400'} ${next.font_size * 72 / 300}px ${family}`
      changes = {
        ...changes,
        baseline_position: Math.round(
          next.y +
            canvasTextBaselineShift(
              measureContext.measureText('M'),
              next.font_size * 72 / 300,
              next.line_height
            )
        )
      }
    }
    updatePage((current) => ({
      ...current,
      textOverlays: current.textOverlays.map((overlay, itemIndex) =>
        itemIndex === index ? { ...overlay, ...changes } : overlay
      )
    }))
  }

  function moveOverlay(index: number, x: number, y: number): void {
    setSelectedSpan(null)
    setSelectedOverlay(index)
    const overlay = page?.textOverlays[index]
    const nextY = Math.max(0, Math.round(y))
    updateOverlay(index, {
      x: Math.max(0, Math.round(x)),
      y: nextY,
      ...(overlay?.baseline_position !== undefined
        ? { baseline_position: overlay.baseline_position + nextY - overlay.y }
        : {})
    })
  }

  function addCanvasMark(box: Rect): void {
    if (!page) return
    updatePage((current) =>
      mode === 'patch'
        ? { ...current, patches: [...current.patches, box] }
        : { ...current, redactions: [...current.redactions, box] }
    )
    setNotice(mode === 'patch' ? 'Whiteout region added.' : 'Redaction marked; apply it to remove the content.')
  }

  async function applyRedactions(): Promise<void> {
    if (!file) return
    const regions = pages.flatMap((item) =>
      item.redactions.map((box) => ({
        page: item.sourceIndex,
        rect: {
          x0: box.x0 * 72 / 300,
          y0: box.y0 * 72 / 300,
          x1: box.x1 * 72 / 300,
          y1: box.y1 * 72 / 300
        }
      }))
    )
    if (!regions.length) {
      setError('Draw a redaction box on a page first.')
      return
    }
    if (!window.confirm('Apply permanent redactions? The selected PDF content will be removed.')) return
    await perform('Applying permanent redactions', async () => {
      rememberCurrent()
      const redacted = await redactPdf(file, regions)
      setDocumentFile(
        redacted,
        pages.map((item) => ({ ...item, redactions: [] }))
      )
      setNotice('Redactions applied permanently.')
    })
  }

  function buildExportEdits() {
    return pages
      .filter(
        (item) =>
          item.patches.length > 0 ||
          item.textOverlays.length > 0 ||
          (item.ocrReady && item.spans.length > 0)
      )
      .map((item) => ({
        page: item.sourceIndex,
        inpaint_regions: item.patches,
        overlays: item.textOverlays,
        ...(item.ocrReady
          ? {
              ocr_spans: item.spans.map(
                ({ text, rect, confidence, font_family, font_weight, italic, color, baseline }) => ({
                  text,
                  rect,
                  confidence,
                  font_family,
                  font_weight,
                  italic,
                  color,
                  baseline
                })
              )
            }
          : {})
      }))
  }

  async function exportPdf(searchable: boolean): Promise<void> {
    if (!file) return
    await perform(searchable ? 'Preparing searchable PDF' : 'Preparing visual PDF', async () => {
      const controller = new AbortController()
      pollAbortRef.current?.abort()
      pollAbortRef.current = controller
      const jobId = await startScanExport(file, buildExportEdits(), searchable, controller.signal)
      await pollJob(jobId, setProgress, controller.signal)
      const output = await downloadJob(
        jobId,
        searchable ? 'searchable.pdf' : 'visual.pdf',
        controller.signal
      )
      setLatestExport(output)
      const saved = await saveDownload(output)
      setNotice(saved ? `${searchable ? 'Searchable' : 'Visual'} PDF saved.` : 'Save cancelled.')
    })
  }

  async function saveLatestExport(): Promise<void> {
    if (!latestExport) return
    try {
      const saved = await saveDownload(latestExport)
      setNotice(saved ? 'Export saved.' : 'Save cancelled.')
    } catch (saveError) {
      setError(friendlyError(saveError))
    }
  }

  function undo(): void {
    const previous = past.at(-1)
    if (!previous || !file) return
    setFuture((items) => [...items, { file, pages: structuredClone(pages) }])
    setPast((items) => items.slice(0, -1))
    if (previous.file === file) {
      setPages(previous.pages)
    } else {
      pendingPagesRef.current = { file: previous.file, pages: previous.pages }
      setFile(previous.file)
    }
    setSelectedSpan(null)
    setNotice('Last edit undone.')
  }

  function redo(): void {
    const next = future.at(-1)
    if (!next || !file) return
    setPast((items) => [...items, { file, pages: structuredClone(pages) }])
    setFuture((items) => items.slice(0, -1))
    if (next.file === file) {
      setPages(next.pages)
    } else {
      pendingPagesRef.current = { file: next.file, pages: next.pages }
      setFile(next.file)
    }
    setSelectedSpan(null)
    setNotice('Edit restored.')
  }

  function selectSpan(index: number): void {
    if (!page) return
    setSelectedOverlay(null)
    setSelectedSpan(index)
    const span = page.spans[index]
    setCorrectedText(span?.text ?? '')
    setPlacingText(false)
    if (mode !== 'patch') setMode('text')
    if (span) void loadSourceFont(span, page.sourceIndex)
  }

  async function loadSourceFont(span: TextBox, pageIndex: number): Promise<void> {
    if (!file || !span.font) return
    const alias = pdfFontAlias(span.font)
    if (loadedPdfFontsRef.current.has(alias)) return
    try {
      const data = await getPdfFont(
        file,
        pageIndex,
        span.font,
        span.font_family ?? 'serif',
        span.font_weight ?? 400,
        span.italic ?? false
      )
      const face = new FontFace(alias, data, {
        weight: String(span.font_weight ?? 400),
        style: span.italic ? 'italic' : 'normal'
      })
      await face.load()
      window.document.fonts.add(face)
      loadedPdfFontsRef.current.set(alias, face)
      setFontRevision((revision) => revision + 1)
    } catch (fontError) {
      setNotice(`Couldn't load the PDF font "${span.font}"; using the closest available family. ${friendlyError(fontError)}`)
    }
  }

  function handleDropPdf(event: DragEvent<HTMLDivElement>): void {
    event.preventDefault()
    const dropped = event.dataTransfer.files[0]
    if (!dropped) return
    if (dropped.type !== 'application/pdf' && !dropped.name.toLowerCase().endsWith('.pdf')) {
      setError('Drop a PDF document to open it.')
      return
    }
    pendingPagesRef.current = null
    setPast([])
    setFuture([])
    setSelectedOverlay(null)
    setFile(dropped)
    setError('')
  }

  const activePageKind = useMemo(() => {
    if (!page) return 'No document'
    if (!page.ocrReady) return 'PDF page'
    if (page.spans.length === 0) return 'Scanned page'
    return page.spans.some((span) => span.source === 'pdf') ? 'Digital PDF' : 'Scanned page'
  }, [page])
  const officeCapability = capabilities?.convert.office_to_pdf
  const officeAvailable =
    typeof officeCapability === 'object' ? officeCapability.available : officeCapability === true
  const officeReason =
    typeof officeCapability === 'object'
      ? officeCapability.reason
      : 'Office conversion is unavailable in this backend build.'
  const htmlCapability = capabilities?.convert.html_to_pdf
  const htmlAvailable =
    typeof htmlCapability === 'object' ? htmlCapability.available : htmlCapability === true
  const htmlReason =
    typeof htmlCapability === 'object'
      ? htmlCapability.reason
      : 'HTML conversion is unavailable in this backend build.'

  return (
    <main className="editor-app" onDragOver={(event) => event.preventDefault()} onDrop={handleDropPdf}>
      <header className="window-header">
        <div className="brand-lockup">
          <div className="brand-mark"><span /><span /><span /></div>
          <div className="brand-name">folio<span>.</span></div>
          <div className="header-divider" />
          <div className="workspace-title">
            <span className="eyebrow">WORKSPACE</span>
            <span className="document-title">{file?.name ?? 'Untitled document'}</span>
          </div>
          {file && <span className="saved-badge"><Icon name="check" size={12} /> On this device</span>}
        </div>
        <div className="header-actions">
          <span className={`service-indicator${serviceOnline ? ' service-indicator--online' : ''}`}>
            <i /> {serviceOnline ? 'PDF service ready' : 'Service offline'}
          </span>
          <button className="button button--primary button--header" disabled={!file || Boolean(busy)} onClick={() => latestExport ? void saveLatestExport() : void exportPdf(false)}>
            <Icon name="download" size={15} />
            {latestExport ? 'Download' : 'Export & download'}
          </button>
        </div>
      </header>

      {!window.desktop && (
        <div className="web-privacy-notice" role="note">
          PDFs are processed temporarily on the server. Original files are deleted when
          processing finishes; job outputs expire after 30 minutes.
        </div>
      )}

      <nav className="main-toolbar" aria-label="PDF editor toolbar">
        <div className="toolbar-group toolbar-group--history">
          <button className="icon-button" disabled={!past.length || Boolean(busy)} onClick={undo} title="Undo"><Icon name="undo" /></button>
          <button className="icon-button" disabled={!future.length || Boolean(busy)} onClick={redo} title="Redo"><Icon name="redo" /></button>
        </div>
        <span className="toolbar-divider" />
        <div className="mode-switch" role="group" aria-label="Editing mode">
          <button className={mode === 'view' ? 'mode-button active' : 'mode-button'} onClick={() => { setMode('view'); setPlacingText(false) }}>
            <Icon name="fit" size={15} /> View
          </button>
          <button className={mode === 'text' ? 'mode-button active' : 'mode-button'} onClick={() => {
            setMode('text')
            setPlacingText(false)
            if (page && page.spans.length === 0) void inspectSelectedPage('text')
          }}>
            <Icon name="file" size={15} /> Edit text
          </button>
          <button className={mode === 'redact' ? 'mode-button active mode-button--redact' : 'mode-button'} onClick={() => { setMode('redact'); setPlacingText(false) }}>
            <Icon name="shield" size={15} /> Redact
          </button>
          <button className={mode === 'patch' ? 'mode-button active mode-button--patch' : 'mode-button'} onClick={() => {
            setMode('patch')
            setPlacingText(false)
            if (page && page.spans.length === 0) void inspectSelectedPage('patch')
          }}>
            <Icon name="scan" size={15} /> Scan patch
          </button>
        </div>
        <span className="toolbar-divider toolbar-divider--right" />
        <div className="toolbar-group toolbar-group--zoom">
          <button className="icon-button" disabled={!file} onClick={() => setZoom((value) => Math.max(0.35, Math.round((value - 0.1) * 100) / 100))} title="Zoom out"><Icon name="minus" /></button>
          <button className="zoom-value" disabled={!file} onClick={() => setZoom(0.82)}>{Math.round(zoom * 100)}%</button>
          <button className="icon-button" disabled={!file} onClick={() => setZoom((value) => Math.min(1.7, Math.round((value + 0.1) * 100) / 100))} title="Zoom in"><Icon name="plus" /></button>
        </div>
        <div className="toolbar-spacer" />
        <button className="button button--quiet toolbar-export" disabled={!file || Boolean(busy)} onClick={() => void exportPdf(false)}>
          <Icon name="image" size={15} /> Visual PDF
        </button>
        <button className="button button--quiet toolbar-export" disabled={!file || Boolean(busy)} onClick={() => void exportPdf(true)}>
          <Icon name="search" size={15} /> Searchable PDF
        </button>
      </nav>

      {error && (
        <div className="alert alert--error" role="alert">
          <span className="alert-symbol">!</span>
          <span>{error}</span>
          <button onClick={() => setError('')} aria-label="Dismiss error"><Icon name="close" size={15} /></button>
        </div>
      )}
      {notice && !error && !busy && (
        <div className="alert alert--notice" role="status">
          <Icon name="check" size={15} /><span>{notice}</span>
          <button onClick={() => setNotice('')} aria-label="Dismiss message"><Icon name="close" size={14} /></button>
        </div>
      )}

      <div className="editor-layout">
        <aside className="page-sidebar">
          <div className="sidebar-heading">
            <div>
              <span className="eyebrow">DOCUMENT</span>
              <h2>Pages <span>{pages.length || '—'}</span></h2>
            </div>
            <button className="icon-button sidebar-more" title="Open a PDF" onClick={() => openInputRef.current?.click()}><Icon name="more" /></button>
          </div>
          {file && document ? (
            <div className="thumbnail-list" aria-label="Page thumbnails">
              {pages.map((item, index) => (
                <div
                  key={item.id}
                  className={`thumbnail-drag-target${draggedPage === index ? ' thumbnail-drag-target--moving' : ''}`}
                  draggable={!busy}
                  onDragStart={(event) => { setDraggedPage(index); event.dataTransfer.effectAllowed = 'move' }}
                  onDragEnd={() => setDraggedPage(null)}
                  onDragOver={(event) => event.preventDefault()}
                  onDrop={(event) => { event.preventDefault(); event.stopPropagation(); void reorderFromDrop(index) }}
                >
                  <span className="drag-grip" title="Drag to reorder">⠿</span>
                  <PageThumbnail document={document} page={item} selected={index === selectedPage} onClick={() => { setSelectedPage(index); setSelectedSpan(null); setSelectedOverlay(null) }} />
                  <div className="thumb-actions">
                    <button onClick={() => { setSelectedPage(index); void rotatePageAt(index) }} title="Rotate page"><Icon name="rotate" size={14} /></button>
                    <button onClick={() => { setSelectedPage(index); void deletePageAt(index) }} title="Delete page"><Icon name="close" size={14} /></button>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="sidebar-empty">
              <div className="empty-pages-icon"><Icon name="file" size={20} /></div>
              <span>Your pages will<br />appear here</span>
            </div>
          )}
          <div className="sidebar-bottom">
            <button className="button button--add-pages" onClick={() => openInputRef.current?.click()}>
              <Icon name="plus" size={16} /> Open a PDF
            </button>
            <button className="button button--merge" disabled={!file || Boolean(busy)} onClick={() => mergeInputRef.current?.click()}>
              <Icon name="merge" size={16} /> Merge another PDF
            </button>
          </div>
        </aside>

        <section className="workspace" aria-label="PDF workspace">
          <div className="canvas-toolbar">
            <div className="canvas-breadcrumb">
              <span>{file ? file.name : 'Your document'}</span>
              {page && <><span className="breadcrumb-separator">/</span><strong>Page {selectedPage + 1}</strong></>}
              <span className={`page-type-pill${activePageKind === 'Scanned page' ? ' page-type-pill--scan' : ''}`}>
                {activePageKind === 'Scanned page' && <Icon name="scan" size={12} />}{activePageKind}
              </span>
            </div>
            <div className="canvas-actions">
              {file && page && (
                <>
                  <button className="button button--canvas" disabled={Boolean(busy)} onClick={() => void inspectSelectedPage()}>
                    <Icon name="wand" size={15} /> Inspect / OCR
                  </button>
                  <button className="button button--canvas" disabled={Boolean(busy)} onClick={() => void rotateSelected()}>
                    <Icon name="rotate" size={15} /> Rotate
                  </button>
                  <button className="button button--canvas button--danger-quiet" disabled={Boolean(busy) || !pages.some((item) => item.redactions.length)} onClick={() => void applyRedactions()}>
                    <Icon name="shield" size={14} /> Apply redactions
                  </button>
                </>
              )}
            </div>
          </div>

          {busy && (
            <div className="operation-progress" role="status" aria-live="polite">
              <div className="progress-copy"><span className="spinner" /><span>{busy}{progress > 0 ? ` · ${progress}%` : '…'}</span></div>
              <div className="progress-track"><span style={{ width: `${Math.max(progress, 4)}%` }} /></div>
            </div>
          )}

          {file && document && page ? (
            <div className="canvas-scroll">
              <div className="canvas-stage">
                <div className="paper-shadow">
                  <PdfPage
                    document={document}
                    page={page}
                    zoom={zoom}
                    mode={mode}
                    placingText={placingText}
                    selectedSpan={selectedSpan}
                    selectedOverlay={selectedOverlay}
                    fontRevision={fontRevision}
                    onSelectSpan={selectSpan}
                    onSelectOverlay={(index) => { setSelectedSpan(null); setSelectedOverlay(index) }}
                    onMoveOverlay={moveOverlay}
                    onDraw={addCanvasMark}
                    onPlaceText={placeText}
                    onDimensions={onDimensions}
                  />
                </div>
                {mode === 'patch' && <div className="canvas-hint"><span className="hint-dot hint-dot--gold" /> Click a word to select it, or drag to white out a region</div>}
                {mode === 'redact' && <div className="canvas-hint"><span className="hint-dot hint-dot--dark" /> Drag to mark content for permanent removal</div>}
                {placingText && <div className="canvas-hint"><span className="hint-dot" /> Click the page to place your text</div>}
              </div>
            </div>
          ) : (
            <div className="welcome-screen">
              <div className="welcome-orbit welcome-orbit--one" />
              <div className="welcome-orbit welcome-orbit--two" />
              <div className="welcome-card">
                <div className="welcome-icon"><Icon name="file" size={26} /></div>
                <span className="eyebrow">A CALMER WAY TO EDIT</span>
                <h1>Your documents,<br /><em>beautifully</em> in order.</h1>
                <p>Open a PDF to organize pages, correct scanned text, and make precise edits.</p>
                <button className="button button--primary welcome-open" onClick={() => openInputRef.current?.click()}>
                  <Icon name="upload" size={16} /> Open a PDF
                </button>
                <button className="button button--outline welcome-open" onClick={() => unlockInputRef.current?.click()}>Unlock a protected PDF…</button>
                <button className="button button--quiet welcome-open" onClick={() => imageInputRef.current?.click()}>Convert images to PDF…</button>
                <span className="welcome-footnote"><Icon name="shield" size={13} /> {window.desktop ? 'Your files stay on this device' : 'Files are processed temporarily'}</span>
              </div>
              <div className="welcome-decoration welcome-decoration--left"><Icon name="file" size={18} /><span>PAGE 01</span></div>
              <div className="welcome-decoration welcome-decoration--right"><Icon name="scan" size={18} /><span>SCAN READY</span></div>
            </div>
          )}
          <footer className="status-bar">
            <div><span className={`status-dot${serviceOnline ? ' status-dot--online' : ''}`} /> {serviceOnline ? (window.desktop ? 'Local processing' : 'Temporary cloud processing') : 'Connect the document service'}</div>
            <div>{page ? `${Math.round(dimensions?.pointsWidth ?? 0)} × ${Math.round(dimensions?.pointsHeight ?? 0)} pt` : 'PDFs up to 100 MB'}</div>
            <div>{page ? `Page ${selectedPage + 1} of ${pages.length}` : (window.desktop ? 'Private by design' : 'Temporary processing')} <span className="status-lock"><Icon name="shield" size={12} /></span></div>
          </footer>
        </section>

        <aside className="inspector">
          <div className="inspector-header">
            <div>
              <span className="eyebrow">TOOLS</span>
              <h2>{mode === 'patch' ? 'Scan patch' : mode === 'redact' ? 'Redactions' : mode === 'text' ? 'Text editor' : 'Inspector'}</h2>
            </div>
            {hasLocalEdits && <span className="unsaved-dot" title="Unexported page edits" />}
          </div>

          {mode === 'text' && (
            <div className="inspector-section">
              <div className="section-title"><span>TEXT CORRECTION</span><span className="section-number">01</span></div>
              <p className="inspector-copy">Select a detected text box on the page to correct it, or add a new text overlay.</p>
              {selectedSpan !== null && page?.spans[selectedSpan] ? (
                <div className="field-stack">
                  <label htmlFor="corrected-text">Selected text</label>
                  <textarea id="corrected-text" rows={3} value={correctedText} onChange={(event) => setCorrectedText(event.target.value)} />
                  <span className="field-help">Bengali and English are supported.</span>
                  <button className="button button--primary button--full" disabled={correctedText.trim() === page.spans[selectedSpan].text.trim()} onClick={applyTextCorrection}><Icon name="check" size={14} /> Save correction</button>
                  <button className="button button--danger-quiet button--full" disabled={!page.spans[selectedSpan].text.trim()} onClick={() => saveSpanText('')}><Icon name="close" size={14} /> Remove selected text</button>
                </div>
              ) : (
                <div className="selection-empty"><Icon name="search" size={17} /><span>{page?.spans.length ? 'Select a highlighted text box to edit it.' : 'Use Inspect / OCR to find text on this page.'}</span></div>
              )}
              {page?.spans.length ? (
                <div className="detected-word-picker">
                  <label htmlFor="detected-word-search">Or find a word</label>
                  <input
                    id="detected-word-search"
                    type="search"
                    value={spanSearch}
                    onChange={(event) => setSpanSearch(event.target.value)}
                    placeholder="Search detected words"
                  />
                  <div className="detected-word-list">
                    {visibleSpans.map(({ span, index }) => (
                      <button
                        key={`detected-word-${index}`}
                        type="button"
                        className={selectedSpan === index ? 'detected-word-option selected' : 'detected-word-option'}
                        aria-pressed={selectedSpan === index}
                        onClick={() => selectSpan(index)}
                      >
                        <span>{span.text}</span>
                        <small>#{index + 1}</small>
                      </button>
                    ))}
                    {!visibleSpans.length && <span className="field-help">No detected words match.</span>}
                    {matchingSpans.length > visibleSpans.length && (
                      <span className="field-help">Showing 60 results. Search to narrow the list.</span>
                    )}
                  </div>
                </div>
              ) : null}
              <div className="inspector-divider" />
              <div className="field-stack">
                <label htmlFor="overlay-copy">Add a text box</label>
                <textarea id="overlay-copy" rows={3} value={overlayText} onChange={(event) => setOverlayText(event.target.value)} placeholder="বাংলা অথবা English…" />
                <label htmlFor="overlay-font-family">Font family</label>
                <select id="overlay-font-family" className="inspector-select" value={overlayFontFamily} onChange={(event) => setOverlayFontFamily(event.target.value)}>
                  {fontOptions.map((option) => (
                    <option key={option.id} value={option.id} disabled={!option.available}>
                      {option.label}{option.available ? '' : ' (unavailable)'}
                    </option>
                  ))}
                </select>
                <div className="field-grid">
                  <label>Font size <input aria-label="Text size" type="number" min={8} max={72} value={overlayFontSize} onChange={(event) => setOverlayFontSize(Math.max(8, Math.min(72, Number(event.target.value))))} /></label>
                  <label>Color <input aria-label="Text color" type="color" value={overlayColor} onChange={(event) => setOverlayColor(event.target.value)} /></label>
                </div>
                <div className="field-row overlay-style-buttons">
                  <button type="button" className={overlayBold ? 'style-toggle active' : 'style-toggle'} onClick={() => setOverlayBold((value) => !value)} aria-pressed={overlayBold}><strong>B</strong> Bold</button>
                  <button type="button" className={overlayItalic ? 'style-toggle active' : 'style-toggle'} onClick={() => setOverlayItalic((value) => !value)} aria-pressed={overlayItalic}><em>I</em> Italic</button>
                </div>
                <button className="button button--outline button--full" disabled={!overlayText.trim() || Boolean(busy)} onClick={() => void beginTextPlacement()}>
                  <Icon name="plus" size={14} /> Place on page
                </button>
              </div>
              {page?.textOverlays.map((overlay, index) => (
                <div className={`layer-row${selectedOverlay === index ? ' layer-row--selected' : ''}`} key={`layer-${index}`}>
                  <button className="layer-select" onClick={() => { setSelectedOverlay(index); setSelectedSpan(null) }}><span className="layer-glyph">T</span><span className="layer-copy">{overlay.text}</span></button>
                  <button aria-label="Remove text box" onClick={() => {
                    updatePage((current) => ({ ...current, textOverlays: current.textOverlays.filter((_, itemIndex) => itemIndex !== index) }))
                    setSelectedOverlay((current) => current === index ? null : current !== null && current > index ? current - 1 : current)
                  }}><Icon name="close" size={14} /></button>
                </div>
              ))}
              {page?.textOverlays[selectedOverlay ?? -1] && (() => {
                const overlay = page.textOverlays[selectedOverlay!]
                const setNumber = (field: 'font_size' | 'rotation' | 'baseline_offset' | 'nudge_x' | 'nudge_y' | 'line_height', value: number): void =>
                  updateOverlay(selectedOverlay!, { [field]: value })
                return (
                  <div className="overlay-controls">
                    <div className="section-title"><span>SELECTED OVERLAY</span><span className="section-number">EDIT</span></div>
                    <label>Font family
                      <select className="inspector-select" value={overlay.font_family} onChange={(event) => updateOverlay(selectedOverlay!, { font_family: event.target.value })}>
                        {fontOptions.map((option) => <option key={option.id} value={option.id} disabled={!option.available}>{option.label}</option>)}
                      </select>
                    </label>
                    <div className="field-grid">
                      <label>Font size (pt) <input type="number" min={1} max={120} step={0.5} value={Number((overlay.font_size * 72 / 300).toFixed(1))} onChange={(event) => setNumber('font_size', Math.round(Number(event.target.value) * 300 / 72))} /></label>
                      <label>Color <input type="color" value={rgbToHex(overlay.color)} onChange={(event) => updateOverlay(selectedOverlay!, { color: hexToRgb(event.target.value) })} /></label>
                    </div>
                    <div className="field-row overlay-style-buttons">
                      <button type="button" className={overlay.font_weight === 700 ? 'style-toggle active' : 'style-toggle'} aria-pressed={overlay.font_weight === 700} onClick={() => updateOverlay(selectedOverlay!, { font_weight: overlay.font_weight === 700 ? 400 : 700 })}><strong>B</strong> Bold</button>
                      <button type="button" className={overlay.italic ? 'style-toggle active' : 'style-toggle'} aria-pressed={overlay.italic} onClick={() => updateOverlay(selectedOverlay!, { italic: !overlay.italic })}><em>I</em> Italic</button>
                    </div>
                    <label>Rotation (degrees)
                      <div className="field-row"><input type="number" min={-180} max={180} value={overlay.rotation} onChange={(event) => setNumber('rotation', Number(event.target.value))} /><button className="button button--quiet" onClick={() => updateOverlay(selectedOverlay!, { rotation: 0 })}>Straighten</button></div>
                    </label>
                    <div className="field-grid">
                      <label>Horizontal nudge (px) <input type="number" value={overlay.nudge_x} onChange={(event) => setNumber('nudge_x', Number(event.target.value))} /></label>
                      <label>Vertical nudge (px) <input type="number" value={overlay.nudge_y} onChange={(event) => setNumber('nudge_y', Number(event.target.value))} /></label>
                      <label>Baseline offset (px) <input type="number" min={-MAX_BASELINE_OFFSET} max={MAX_BASELINE_OFFSET} value={overlay.baseline_offset} onChange={(event) => setNumber('baseline_offset', Number(event.target.value))} /></label>
                      <label>Line height <input type="number" min={0.5} max={4} step={0.1} value={overlay.line_height} onChange={(event) => setNumber('line_height', Number(event.target.value))} /></label>
                    </div>
                    <label>Alignment
                      <select className="inspector-select" value={overlay.align} onChange={(event) => updateOverlay(selectedOverlay!, { align: event.target.value as TextOverlay['align'] })}>
                        <option value="left">Left</option><option value="center">Center</option><option value="right">Right</option>
                      </select>
                    </label>
                    <span className="field-help">Select the overlay, then use arrow keys to nudge it (Shift + arrow moves 5 px).</span>
                  </div>
                )
              })()}
            </div>
          )}

          {mode === 'patch' && (
            <div className="inspector-section">
              <div className="section-title"><span>WHITEOUT BRUSH</span><span className="section-number">01</span></div>
              <p className="inspector-copy">Brush over an unwanted area. The export removes the selected image region and preserves your original PDF.</p>
              {!page?.spans.length && (
                <button className="button button--outline button--full" disabled={Boolean(busy)} onClick={() => void inspectSelectedPage()}>
                  <Icon name="wand" size={14} /> Find selectable words (Inspect / OCR)
                </button>
              )}
              {selectedSpan !== null && page?.spans[selectedSpan] && (
                <>
                  <div className="inspector-divider" />
                  <div className="section-title"><span>SELECTED WORD</span><span className="section-number">EDIT</span></div>
                  <div className="field-stack">
                    <label htmlFor="patch-word-replacement">Replace this word</label>
                    <textarea id="patch-word-replacement" rows={2} value={correctedText} onChange={(event) => setCorrectedText(event.target.value)} />
                    <button className="button button--primary button--full" disabled={!correctedText.trim() || correctedText.trim() === page.spans[selectedSpan].text.trim()} onClick={applyTextCorrection}><Icon name="check" size={14} /> Replace selected word</button>
                    <button className="button button--danger-quiet button--full" disabled={!page.spans[selectedSpan].text.trim()} onClick={() => saveSpanText('')}><Icon name="close" size={14} /> White out selected word</button>
                  </div>
                  <div className="inspector-divider" />
                </>
              )}
              <div className="patch-swatch"><span /><div><strong>Clean whiteout</strong><small>Inpainting on export</small></div></div>
              <div className="tool-count">{page?.patches.length ?? 0} regions on this page</div>
              {page?.patches.map((_, index) => <div className="layer-row" key={`patch-row-${index}`}><span className="layer-glyph layer-glyph--patch" /><span className="layer-copy">Patch region {index + 1}</span><button aria-label="Remove patch region" onClick={() => updatePage((current) => ({ ...current, patches: current.patches.filter((_, itemIndex) => itemIndex !== index) }))}><Icon name="close" size={14} /></button></div>)}
              <button className="button button--outline button--full inspector-bottom-action" disabled={!page?.patches.length} onClick={() => updatePage((current) => ({ ...current, patches: [] }))}>Clear page patches</button>
            </div>
          )}

          {mode === 'redact' && (
            <div className="inspector-section">
              <div className="section-title"><span>PERMANENT REDACTION</span><span className="section-number">01</span></div>
              <div className="security-note"><Icon name="shield" size={17} /><span>Redacted content is removed from the PDF, not just covered.</span></div>
              <p className="inspector-copy">Drag over sensitive text or images. Apply redactions when you are ready.</p>
              <div className="tool-count">{pages.reduce((total, item) => total + item.redactions.length, 0)} regions marked</div>
              {page?.redactions.map((_, index) => <div className="layer-row" key={`redact-row-${index}`}><span className="layer-glyph layer-glyph--redact" /><span className="layer-copy">Page region {index + 1}</span><button aria-label="Remove redaction mark" onClick={() => updatePage((current) => ({ ...current, redactions: current.redactions.filter((_, itemIndex) => itemIndex !== index) }))}><Icon name="close" size={14} /></button></div>)}
              <button className="button button--danger button--full inspector-bottom-action" disabled={!pages.some((item) => item.redactions.length) || Boolean(busy)} onClick={() => void applyRedactions()}><Icon name="shield" size={14} /> Apply redactions</button>
            </div>
          )}

          {mode === 'view' && (
            <div className="inspector-section inspector-section--overview">
              <div className="document-preview-icon"><Icon name={page ? 'file' : 'scan'} size={21} /></div>
              <strong>{file ? file.name : 'Nothing open yet'}</strong>
              <span className="overview-copy">{file ? `${pages.length} pages · ${activePageKind}` : 'Open a PDF to see page details and editing tools.'}</span>
              {file && (
                <>
                  <div className="overview-detail"><span>Selected page</span><strong>{selectedPage + 1} / {pages.length}</strong></div>
                  <div className="overview-detail"><span>Zoom</span><strong>{Math.round(zoom * 100)}%</strong></div>
                  <div className="overview-detail"><span>Text regions</span><strong>{page?.spans.length ?? 0}</strong></div>
                  <button className="button button--outline button--full inspector-bottom-action" disabled={Boolean(busy)} onClick={() => void inspectSelectedPage()}><Icon name="wand" size={14} /> Inspect / run OCR</button>
                  <button className="button button--quiet button--full" disabled={Boolean(busy)} onClick={() => setMode('text')}>Edit page text</button>
                </>
              )}
              <div className="privacy-card"><Icon name="shield" size={15} /><span><strong>{window.desktop ? 'Private by design' : 'Temporary processing'}</strong><small>{window.desktop ? 'Documents are processed locally.' : 'PDFs are sent to the service and deleted after processing.'}</small></span></div>
              {file && (
                <div className="document-tools">
                  <div className="section-title"><span>ORGANIZE & EDIT</span></div>
                  <button className="button button--outline button--full" disabled={Boolean(busy)} onClick={() => void splitDocument()}>Split PDF…</button>
                  <button className="button button--outline button--full" disabled={Boolean(busy) || !page} onClick={() => page && void exportOperation('Extracting page', () => extractPages(file, [page.sourceIndex]))}>Extract selected page</button>
                  <button className="button button--outline button--full" disabled={Boolean(busy)} onClick={() => void exportOperation('Compressing PDF', () => compressPdf(file))}>Compress PDF</button>
                  <button className="button button--outline button--full" disabled={Boolean(busy) || !page} onClick={() => void cropSelectedPage()}>Crop selected page…</button>
                  <button className="button button--outline button--full" disabled={Boolean(busy)} onClick={() => void numberCurrentPages()}>Add page numbers</button>
                  <button className="button button--outline button--full" disabled={Boolean(busy)} onClick={() => void watermarkCurrentPdf()}>Add watermark…</button>
                  <button className="button button--outline button--full" disabled={Boolean(busy)} onClick={() => void protectCurrentPdf()}>Protect PDF…</button>
                  <button className="button button--outline button--full" disabled={Boolean(busy)} onClick={() => {
                    const password = window.prompt('Password for this PDF')
                    if (password !== null) void exportOperation('Unlocking PDF', () => unlockPdf(file, password))
                  }}>Unlock PDF…</button>

                  <div className="section-title document-tools-heading"><span>CONVERT</span></div>
                  <button className="button button--outline button--full" disabled={Boolean(busy)} onClick={() => imageInputRef.current?.click()}>JPG / PNG to PDF…</button>
                  <button className="button button--outline button--full" disabled={Boolean(busy)} onClick={() => void exportOperation('Converting PDF to images', () => pdfToImages(file, 'png'))}>PDF to PNG images…</button>
                  <button className="button button--outline button--full" disabled={Boolean(busy)} onClick={() => void exportOperation('Extracting PDF text', () => pdfToText(file))}>PDF to text</button>
                  <button className="button button--outline button--full" disabled={!officeAvailable || Boolean(busy)} title={officeReason} onClick={() => officeInputRef.current?.click()}>Office to PDF {officeAvailable ? '' : '(unavailable)'}</button>
                  <button className="button button--outline button--full" disabled={!htmlAvailable || Boolean(busy)} title={htmlReason} onClick={() => htmlInputRef.current?.click()}>HTML to PDF {htmlAvailable ? '' : '(unavailable)'}</button>
                </div>
              )}
            </div>
          )}

          <div className="inspector-footer">
            <span className={`service-chip${serviceOnline ? ' service-chip--online' : ''}`}><i /> {serviceOnline ? 'API connected' : 'API disconnected'}</span>
            {latestExport && <button className="button button--download-small" onClick={() => void saveLatestExport()}><Icon name="download" size={14} /> Download latest export</button>}
          </div>
        </aside>
      </div>

      <input ref={openInputRef} className="visually-hidden" type="file" accept="application/pdf,.pdf" onChange={handleOpen} />
      <input ref={mergeInputRef} className="visually-hidden" type="file" accept="application/pdf,.pdf" multiple onChange={(event) => void handleMerge(event)} />
      <input ref={imageInputRef} className="visually-hidden" type="file" accept="image/png,image/jpeg,.png,.jpg,.jpeg" multiple onChange={(event) => void handleImagesToPdf(event)} />
      <input ref={unlockInputRef} className="visually-hidden" type="file" accept="application/pdf,.pdf" onChange={(event) => void handleUnlockFile(event)} />
      <input ref={officeInputRef} className="visually-hidden" type="file" accept=".doc,.docx,.odt,.ppt,.pptx,.odp,.xls,.xlsx,.ods" onChange={(event) => void handleOfficeConversion(event)} />
      <input ref={htmlInputRef} className="visually-hidden" type="file" accept="text/html,.html,.htm" onChange={(event) => void handleHtmlConversion(event)} />
    </main>
  )

  async function rotatePageAt(index: number): Promise<void> {
    setSelectedPage(index)
    const target = pages[index]
    if (!file || !target) return
    if (
      (target.patches.length || target.textOverlays.length || target.redactions.length) &&
      !window.confirm('Rotating this page also clears its pending canvas edits. Continue?')
    ) {
      return
    }
    await perform('Rotating page', async () => {
      rememberCurrent()
      const nextFile = await rotatePages(file, [target.sourceIndex], 90)
      setDocumentFile(
        nextFile,
        pages.map((item, pageIndex) =>
          pageIndex === index
            ? { ...item, rotation: 0, spans: [], patches: [], redactions: [], textOverlays: [], ocrReady: false }
            : item
        )
      )
      setNotice(`Page ${index + 1} rotated.`)
    })
  }

  async function deletePageAt(index: number): Promise<void> {
    setSelectedPage(index)
    const target = pages[index]
    if (!file || !target || pages.length <= 1) {
      setError('A PDF must contain at least one page.')
      return
    }
    await perform('Removing page', async () => {
      rememberCurrent()
      const nextFile = await deletePages(file, [target.sourceIndex])
      const nextPages = pages.filter((_, pageIndex) => pageIndex !== index).map((item, sourceIndex) => ({ ...item, sourceIndex }))
      setDocumentFile(nextFile, nextPages)
      setSelectedPage(Math.max(0, Math.min(index, nextPages.length - 1)))
      setNotice('Page removed.')
    })
  }
}
