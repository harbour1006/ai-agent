import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    strictPort: true,
    proxy: { '/api': { target: process.env.API_ORIGIN || 'http://127.0.0.1:8000' } },
  },
  test: { environment: 'jsdom', include: ['src/**/*.test.tsx'] },
})
