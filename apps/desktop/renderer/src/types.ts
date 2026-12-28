export type EditMode = 'view' | 'text' | 'redact' | 'patch'

export interface Rect {
  x0: number
  y0: number
  x1: number
  y1: number
}

export interface OCRSpan {
  text: string
  rect: Rect
  confidence?: number | null
  font_family?: string | null
  font_weight?: 400 | 700 | null
  italic?: boolean | null
  color?: [number, number, number] | null
  baseline?: number | null
}

export interface TextBox extends OCRSpan {
  source: 'pdf' | 'ocr'
  font?: string
  font_family?: string | null
  font_size?: number
  font_weight?: 400 | 700 | null
  italic?: boolean | null
  color?: [number, number, number] | null
  baseline?: number | null
}

export interface TextOverlay {
  text: string
  x: number
  y: number
  font_size: number
  color: [number, number, number]
  font_family: string
  font_name?: string | null
  font_weight: 400 | 700
  italic: boolean
  rotation: number
  baseline_offset: number
  baseline_position?: number
  max_width?: number
  nudge_x: number
  nudge_y: number
  align: 'left' | 'center' | 'right'
  line_height: number
}

export interface PageState {
  id: string
  sourceIndex: number
  rotation: number
  spans: TextBox[]
  patches: Rect[]
  redactions: Rect[]
  textOverlays: TextOverlay[]
  ocrReady: boolean
}

export interface PageDimensions {
  width: number
  height: number
  pointsWidth: number
  pointsHeight: number
}

export interface TextInspectionSpan {
  page: number
  text: string
  rect: [number, number, number, number]
  font: string
  font_size: number
  font_family?: string
  font_weight?: 400 | 700
  italic?: boolean
  color?: [number, number, number]
  baseline?: number
}

export interface OCRPageResult {
  page: number
  width: number
  height: number
  spans: OCRSpan[]
}
