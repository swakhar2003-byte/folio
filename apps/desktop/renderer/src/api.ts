import type {
  OCRPageResult,
  OCRSpan,
  TextInspectionSpan
} from './types'

const configuredApiBase = import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000'
const API_BASE = (() => {
  const parsed = new URL(configuredApiBase)
  if (parsed.hostname === 'localhost') parsed.hostname = '127.0.0.1'
  return parsed.origin
})()

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message)
    this.name = 'ApiError'
  }
}

async function request(
  path: string,
  init?: RequestInit,
  timeoutMs = 120_000
): Promise<Response> {
  let response: Response
  const controller = new AbortController()
  let timedOut = false
  const abortFromCaller = (): void => controller.abort()
  if (init?.signal?.aborted) controller.abort()
  else init?.signal?.addEventListener('abort', abortFromCaller, { once: true })
  const timer = window.setTimeout(() => {
    timedOut = true
    controller.abort()
  }, timeoutMs)
  try {
    response = await fetch(`${API_BASE}${path}`, { ...init, signal: controller.signal })
  } catch (error) {
    if (init?.signal?.aborted) throw new DOMException('Aborted', 'AbortError')
    if (timedOut) {
      throw new ApiError(`The PDF service did not respond within ${Math.round(timeoutMs / 1000)} seconds.`, 408)
    }
    const detail = error instanceof Error ? error.message : 'Connection failed.'
    throw new ApiError(`Cannot connect to the PDF service at ${API_BASE}. ${detail}`, 0)
  } finally {
    window.clearTimeout(timer)
    init?.signal?.removeEventListener('abort', abortFromCaller)
  }

  if (!response.ok) {
    let message = `Request failed (${response.status}).`
    try {
      const body = await response.json()
      message = body?.error?.message ?? body?.detail ?? message
      if (typeof message !== 'string') message = JSON.stringify(message)
    } catch {
      // Preserve the HTTP status when the server does not return JSON.
    }
    throw new ApiError(message, response.status)
  }
  return response
}

function upload(file: File, fields: Record<string, string> = {}): FormData {
  const form = new FormData()
  form.append('file', file, file.name)
  for (const [name, value] of Object.entries(fields)) form.append(name, value)
  return form
}

export interface JobStatus {
  job_id: string
  kind: string
  status: 'queued' | 'running' | 'completed' | 'failed'
  progress: number
  error?: { code: string; message: string }
}

export async function healthCheck(): Promise<void> {
  await request('/v1/health')
}

export interface FontOption {
  id: string
  label: string
  family: string
  available: boolean
}

export interface ServiceCapabilities {
  organize: Record<string, boolean>
  convert: Record<string, boolean | { available: boolean; reason: string }>
  edit_security: Record<string, boolean>
}

export async function getFontOptions(): Promise<FontOption[]> {
  const response = await request('/v1/fonts')
  return response.json()
}

export async function getCapabilities(): Promise<ServiceCapabilities> {
  const response = await request('/v1/capabilities')
  return response.json()
}

export async function inspectText(file: File, page: number): Promise<TextInspectionSpan[]> {
  const response = await request('/v1/pdf/text-boxes', {
    method: 'POST',
    body: upload(file, { pages: JSON.stringify([page]) })
  })
  return response.json()
}

export async function getPdfFont(
  file: File,
  page: number,
  fontName: string,
  fontFamily: string,
  fontWeight: 400 | 700,
  italic: boolean
): Promise<ArrayBuffer> {
  const response = await request('/v1/pdf/font', {
    method: 'POST',
    body: upload(file, {
      page: String(page),
      font_name: fontName,
      font_family: fontFamily,
      font_weight: String(fontWeight),
      italic: String(italic)
    })
  })
  return response.arrayBuffer()
}

export async function recognizePage(file: File, page: number): Promise<OCRPageResult> {
  const params = new URLSearchParams({
    pages: String(page),
    dpi: '300',
    languages: 'ben+eng',
    deskew: 'false',
    denoise: 'true'
  })
  const response = await request(`/v1/scan/ocr?${params}`, {
    method: 'POST',
    body: upload(file)
  })
  const results: OCRPageResult[] = await response.json()
  const found = results.find((result) => result.page === page)
  if (!found) throw new ApiError('OCR did not return this page.', 500)
  return found
}

export async function deletePages(file: File, pages: number[]): Promise<File> {
  return awaitPdf('/v1/pdf/delete-pages', file, { pages: JSON.stringify(pages) })
}

export async function extractPages(file: File, pages: number[]): Promise<File> {
  return awaitPdf('/v1/pdf/extract-pages', file, { pages: JSON.stringify(pages) })
}

export async function splitPdf(
  file: File,
  ranges: Array<{ start: number; end: number }>
): Promise<File> {
  return awaitPdf('/v1/pdf/split', file, { ranges: JSON.stringify(ranges) })
}

export async function compressPdf(file: File): Promise<File> {
  return awaitPdf('/v1/pdf/compress', file, {})
}

export async function cropPdf(
  file: File,
  regions: Array<{ page: number; rect: { x0: number; y0: number; x1: number; y1: number } }>
): Promise<File> {
  return awaitPdf('/v1/pdf/crop', file, { regions: JSON.stringify(regions) })
}

export async function addPageNumbers(file: File, start = 1): Promise<File> {
  return awaitPdf('/v1/pdf/page-numbers', file, { start: String(start) })
}

export async function watermarkPdf(file: File, text: string): Promise<File> {
  return awaitPdf('/v1/pdf/watermark', file, { text })
}

export async function protectPdf(file: File, password: string): Promise<File> {
  return awaitPdf('/v1/pdf/protect', file, { password })
}

export async function unlockPdf(file: File, password: string): Promise<File> {
  return awaitPdf('/v1/pdf/unlock', file, { password })
}

export async function rotatePages(file: File, pages: number[], degrees: number): Promise<File> {
  return awaitPdf('/v1/pdf/rotate', file, {
    pages: JSON.stringify(pages),
    degrees: String(degrees)
  })
}

export async function reorderPages(file: File, pages: number[]): Promise<File> {
  return awaitPdf('/v1/pdf/reorder', file, { pages: JSON.stringify(pages) })
}

export async function mergePdfs(files: File[]): Promise<File> {
  const form = new FormData()
  for (const file of files) form.append('files', file, file.name)
  return responseAsPdf(await request('/v1/pdf/merge', { method: 'POST', body: form }), 'merged.pdf')
}

export async function imagesToPdf(files: File[]): Promise<File> {
  const form = new FormData()
  for (const file of files) form.append('files', file, file.name)
  return responseAsPdf(
    await request('/v1/convert/images-to-pdf', { method: 'POST', body: form }),
    'images.pdf'
  )
}

export async function officeToPdf(file: File): Promise<File> {
  return awaitPdf('/v1/convert/office-to-pdf', file, {})
}

export async function htmlToPdf(file: File): Promise<File> {
  return awaitPdf('/v1/convert/html-to-pdf', file, {})
}

export async function pdfToImages(file: File, format: 'png' | 'jpeg' = 'png'): Promise<File> {
  return awaitPdf('/v1/convert/pdf-to-images', file, { format, dpi: '150' })
}

export async function pdfToText(file: File): Promise<File> {
  return awaitPdf('/v1/convert/pdf-to-text', file, {})
}

export async function redactPdf(
  file: File,
  regions: Array<{ page: number; rect: { x0: number; y0: number; x1: number; y1: number } }>
): Promise<File> {
  return awaitPdf('/v1/pdf/redactions', file, { regions: JSON.stringify(regions) })
}

async function awaitPdf(path: string, file: File, fields: Record<string, string>): Promise<File> {
  const response = await request(path, { method: 'POST', body: upload(file, fields) })
  return responseAsPdf(response, 'edited.pdf')
}

async function responseAsPdf(response: Response, fallbackName: string): Promise<File> {
  const disposition = response.headers.get('content-disposition') ?? ''
  const encoded = disposition.match(/filename\*\s*=\s*(?:UTF-8'')?("?)([^";]+)\1/i)?.[2]
  const plain = disposition.match(/filename\s*=\s*"((?:[^"\\]|\\.)*)"|filename\s*=\s*([^;]+)/i)
  let filename = fallbackName
  try {
    filename = encoded
      ? decodeURIComponent(encoded)
      : (plain?.[1] ?? plain?.[2] ?? fallbackName).replace(/\\(.)/g, '$1').trim()
  } catch {
    filename = fallbackName
  }
  filename = filename.split(/[\\/]/).pop()?.replace(/[\u0000-\u001f]/g, '') || fallbackName
  const blob = await response.blob()
  return new File([blob], filename, {
    type: response.headers.get('content-type')?.split(';', 1)[0] || blob.type || 'application/pdf'
  })
}

export interface ScanPageEdit {
  page: number
  inpaint_regions: Array<{ x0: number; y0: number; x1: number; y1: number }>
  overlays: Array<{
    text: string
    x: number
    y: number
    font_size: number
    color: [number, number, number]
    font_family?: string
    font_weight?: 400 | 700
    italic?: boolean
    rotation?: number
    baseline_offset?: number
    baseline_position?: number
    max_width?: number
    nudge_x?: number
    nudge_y?: number
    align?: 'left' | 'center' | 'right'
    line_height?: number
  }>
  ocr_spans?: OCRSpan[]
}

export async function startScanExport(
  file: File,
  edits: ScanPageEdit[],
  searchable: boolean,
  signal?: AbortSignal
): Promise<string> {
  const normalizedEdits: ScanPageEdit[] = edits.map((edit) => ({
    ...edit,
    page: Math.round(Number(edit.page)),
    inpaint_regions: (edit.inpaint_regions ?? []).map((region) => ({
      x0: Math.round(Number(region.x0)),
      y0: Math.round(Number(region.y0)),
      x1: Math.round(Number(region.x1)),
      y1: Math.round(Number(region.y1)),
    })),
    overlays: (edit.overlays ?? []).map((overlay) => ({
      ...overlay,
      x: Math.round(Number(overlay.x)),
      y: Math.round(Number(overlay.y)),
      font_size: Math.round(Number(overlay.font_size)),
      color: [
        Math.round(Number(overlay.color?.[0] ?? 0)),
        Math.round(Number(overlay.color?.[1] ?? 0)),
        Math.round(Number(overlay.color?.[2] ?? 0)),
      ],
    })),
    ocr_spans: edit.ocr_spans?.map((span) => ({
      ...span,
      rect: {
        x0: Math.round(Number(span.rect.x0)),
        y0: Math.round(Number(span.rect.y0)),
        x1: Math.round(Number(span.rect.x1)),
        y1: Math.round(Number(span.rect.y1)),
      },
    })),
  }))

  const form = upload(file, {
    edits: JSON.stringify(normalizedEdits),
    dpi: '300',
    searchable: String(searchable),
    languages: 'ben+eng',
    engine: 'tesseract',
    deskew: 'false',
    denoise: 'true'
  })
  const response = await request('/v1/scan/export/jobs', {
    method: 'POST',
    body: form,
    signal
  })
  const result: { job_id: string } = await response.json()
  return result.job_id
}

export async function startOcrJob(file: File, page: number, signal?: AbortSignal): Promise<string> {
  const params = new URLSearchParams({
    pages: String(page),
    dpi: '300',
    languages: 'ben+eng',
    deskew: 'false'
  })
  const response = await request(`/v1/scan/ocr/jobs?${params}`, {
    method: 'POST',
    body: upload(file),
    signal
  })
  const result: { job_id: string } = await response.json()
  return result.job_id
}

export async function downloadOcrJob(jobId: string, signal?: AbortSignal): Promise<OCRPageResult[]> {
  const response = await request(
    `/v1/jobs/${encodeURIComponent(jobId)}/download`,
    signal ? { signal } : undefined
  )
  return response.json()
}

export async function pollJob(
  jobId: string,
  onProgress: (progress: number) => void,
  signal: AbortSignal
): Promise<void> {
  while (!signal.aborted) {
    const response = await request(`/v1/jobs/${encodeURIComponent(jobId)}`, { signal }, 20_000)
    const state: JobStatus = await response.json()
    onProgress(state.progress)
    if (state.status === 'completed') return
    if (state.status === 'failed') {
      throw new ApiError(state.error?.message ?? 'Document job failed.', 500)
    }
    await new Promise<void>((resolve, reject) => {
      const finish = (): void => {
        signal.removeEventListener('abort', abort)
        resolve()
      }
      const abort = (): void => {
        window.clearTimeout(timer)
        signal.removeEventListener('abort', abort)
        reject(new DOMException('Aborted', 'AbortError'))
      }
      const timer = window.setTimeout(finish, 700)
      signal.addEventListener('abort', abort, { once: true })
      if (signal.aborted) abort()
    })
  }
  throw new DOMException('Aborted', 'AbortError')
}

export async function downloadJob(
  jobId: string,
  fallbackName: string,
  signal?: AbortSignal
): Promise<File> {
  const response = await request(
    `/v1/jobs/${encodeURIComponent(jobId)}/download`,
    signal ? { signal } : undefined
  )
  return responseAsPdf(response, fallbackName)
}

export async function loadBengaliFont(): Promise<FontFace> {
  const response = await request('/v1/fonts/bengali')
  const buffer = await response.arrayBuffer()
  const face = new FontFace('Editor Noto Bengali', buffer)
  await face.load()
  document.fonts.add(face)
  return face
}

export async function saveDownload(file: File): Promise<boolean> {
  if (window.desktop?.saveFile) {
    return (await window.desktop.saveFile(file.name, await file.arrayBuffer())) !== null
  }
  const objectUrl = URL.createObjectURL(file)
  const link = document.createElement('a')
  link.href = objectUrl
  link.download = file.name
  link.style.display = 'none'
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1_000)
  return true
}

