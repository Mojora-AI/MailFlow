import { fileURLToPath, URL } from 'node:url'

import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig(() => {
  const frontendPort = 15280
  const backendPort = 18130

  return {
    plugins: [react()],
    resolve: {
      alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
    },
    server: {
      host: '127.0.0.1',
      port: frontendPort,
      strictPort: true,
      // The API is proxied so that the browser sees one origin. That keeps the
      // HttpOnly refresh cookie first-party in development, exactly as it will
      // be behind the production reverse proxy.
      proxy: {
        '/api': {
          target: `http://127.0.0.1:${backendPort}`,
          changeOrigin: false,
        },
      },
    },
    preview: { host: '127.0.0.1', port: frontendPort, strictPort: true },
    // No source maps in the shipped bundle: they would publish the full client
    // source next to it. Development keeps them (Vite's dev server serves its own).
    build: { outDir: 'dist', sourcemap: false },
    test: {
      globals: true,
      environment: 'jsdom',
      css: false,
      restoreMocks: true,
    },
  }
})
