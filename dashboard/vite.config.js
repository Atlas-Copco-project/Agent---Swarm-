import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// In dev mode, /api requests are proxied to the FastAPI backend so the
// dashboard and backend can run on their own ports without CORS setup.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
  },
})
