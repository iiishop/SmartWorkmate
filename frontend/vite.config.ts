import react from '@vitejs/plugin-react'
import tailwind from '@tailwindcss/vite'
import { defineConfig } from 'vitest/config'

const api = process.env.SWM_API_ORIGIN ?? 'http://127.0.0.1:8000'
// Keep the browser Host paired with Origin for the server's same-origin check.
const proxy = { '/api': { target: api, changeOrigin: false } }

export default defineConfig({
  plugins: [react(), tailwind()],
  base: '/',
  server: { proxy },
  preview: { proxy },
  build: { outDir: '../smartworkmate/web_dist', emptyOutDir: true },
  test: { environment: 'jsdom', setupFiles: ['./src/test-setup.ts'] },
})
