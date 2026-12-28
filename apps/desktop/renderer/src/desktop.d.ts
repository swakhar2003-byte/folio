export {}

declare global {
  interface Window {
    desktop?: {
      platform: string
      saveFile: (name: string, data: ArrayBuffer) => Promise<string | null>
    }
  }
}
