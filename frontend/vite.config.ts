import { fileURLToPath, URL } from 'node:url'

import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

// the agent API (python -m agents.incident_agent.serve) on the same origin in development, as in production
const API_TARGET = process.env.API_TARGET ?? 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  build: {
    // Vite's default is Safari / iOS 16.4+; older iPhones (iOS 15.4–16.3) showed a white page. The code itself
    // needs 15.4 (Array.at, structuredClone, crypto.randomUUID). Syntax is lowered by the build, but a regex
    // feature cannot be: remark-gfm's email autolinks used a lookbehind until mdast-util-gfm-autolink-literal
    // 2.0.1, hence the override to 2.0.0 in package.json.
    target: ['es2022', 'chrome111', 'edge111', 'firefox114', 'safari15.4', 'ios15.4'],
    chunkSizeWarningLimit: 700, // one bundle of ~170 kB gzip (React, Radix, markdown) is fine for this app
  },
  server: {
    host: '127.0.0.1',
    proxy: { '/api': { target: API_TARGET, changeOrigin: false } },
  },
  test: {
    environment: 'node',
  },
})
