import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const backend = process.env.GATEKEEP_BACKEND ?? 'http://127.0.0.1:8811'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5273,
    proxy: {
      '/api': { target: backend, changeOrigin: true },
      '/git': { target: backend, changeOrigin: true },
    },
  },
})
