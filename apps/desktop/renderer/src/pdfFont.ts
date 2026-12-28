export function pdfFontAlias(fontName: string): string {
  const family = fontName.replace(/[^a-zA-Z0-9_-]/g, '_')
  return `PDFEmbedded_${family || 'Font'}`
}
