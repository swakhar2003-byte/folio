import { app, BrowserWindow, dialog, ipcMain, net, protocol } from 'electron'
import { writeFile } from 'node:fs/promises'
import { basename, extname, isAbsolute, join, relative, resolve, sep } from 'node:path'
import { pathToFileURL } from 'node:url'

ipcMain.handle('save-file', async (event, suggestedName: unknown, data: unknown) => {
  if (
    typeof suggestedName !== 'string' ||
    !(data instanceof ArrayBuffer) ||
    data.byteLength > 300 * 1024 * 1024
  ) {
    throw new Error('Invalid file save request.')
  }
  const defaultName = basename(suggestedName) || 'document.pdf'
  const extension = extname(defaultName).replace(/^\./, '').toLowerCase()
  const parent = BrowserWindow.fromWebContents(event.sender) ?? undefined
  const options = {
    title: 'Save document',
    defaultPath: defaultName,
    filters: extension ? [{ name: `${extension.toUpperCase()} file`, extensions: [extension] }] : []
  }
  const result = parent
    ? await dialog.showSaveDialog(parent, options)
    : await dialog.showSaveDialog(options)
  if (result.canceled || !result.filePath) return null
  await writeFile(result.filePath, Buffer.from(data))
  return result.filePath
})

protocol.registerSchemesAsPrivileged([
  {
    scheme: 'app',
    privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true }
  }
])

function createWindow(): void {
  const window = new BrowserWindow({
    width: 1440,
    height: 960,
    minWidth: 960,
    minHeight: 640,
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true
    }
  })

  if (process.env.ELECTRON_RENDERER_URL) {
    void window.loadURL(process.env.ELECTRON_RENDERER_URL)
  } else {
    void window.loadURL('app://renderer/index.html')
  }
}

app.whenReady().then(() => {
  const rendererRoot = resolve(__dirname, '../renderer')
  protocol.handle('app', (request) => {
    const url = new URL(request.url)
    if (url.host !== 'renderer' || request.method !== 'GET') {
      return new Response('Not found', { status: 404 })
    }
    const requestPath = decodeURIComponent(url.pathname)
    const assetPath = resolve(rendererRoot, `.${requestPath}`)
    const relativePath = relative(rendererRoot, assetPath)
    if (
      relativePath === '..' ||
      relativePath.startsWith(`..${sep}`) ||
      isAbsolute(relativePath)
    ) {
      return new Response('Not found', { status: 404 })
    }
    return net.fetch(pathToFileURL(assetPath).toString())
  })

  createWindow()

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow()
    }
  })
})

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit()
  }
})
