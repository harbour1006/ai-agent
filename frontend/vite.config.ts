import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    strictPort: true,
    proxy: { '/api': { target: process.env.API_ORIGIN || 'http://127.0.0.1:8000' } },
  },
  // Keep concurrent jsdom/Ant Design renders within the local runner's CPU budget.
  test: { environment: 'jsdom', maxWorkers: 3, include: ['src/**/*.test.tsx'] },
})
