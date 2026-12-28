import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

const configDirectory = dirname(fileURLToPath(import.meta.url))
const rendererRoot = resolve(configDirectory, '../desktop/renderer')

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'VITE_')
  const configuredApiBase = env.VITE_API_BASE_URL?.trim()

  if (mode === 'production' && !configuredApiBase) {
    throw new Error('Set VITE_API_BASE_URL to the deployed PDF API before building.')
  }

  const apiUrl = new URL(configuredApiBase || 'http://127.0.0.1:8000')
  if (
    mode === 'production' &&
    (apiUrl.protocol !== 'https:' ||
      ['localhost', '127.0.0.1', '0.0.0.0'].includes(apiUrl.hostname))
  ) {
    throw new Error('Production VITE_API_BASE_URL must use a public HTTPS API URL.')
  }

  const policy = [
    "default-src 'self'",
    "base-uri 'self'",
    "object-src 'none'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    `connect-src 'self' ${apiUrl.origin}`,
    `font-src 'self' ${apiUrl.origin} data:`,
    "worker-src 'self' blob:"
  ].join('; ')

  return {
    root: rendererRoot,
    base: '/',
    plugins: [
      react(),
      {
        name: 'web-content-security-policy',
        transformIndexHtml(html) {
          const meta = `<meta http-equiv="Content-Security-Policy" content="${policy}" />`
          return html.replace(
            /<meta\s+http-equiv="Content-Security-Policy"[^>]*\/?>/i,
            mode === 'production' ? meta : ''
          )
        }
      }
    ],
    server: {
      host: '127.0.0.1',
      port: 5174,
      strictPort: true
    },
    build: {
      outDir: resolve(configDirectory, 'dist'),
      emptyOutDir: true,
      rollupOptions: {
        input: resolve(rendererRoot, 'index.html')
      }
    }
  }
})
