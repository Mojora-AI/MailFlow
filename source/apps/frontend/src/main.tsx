import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter } from 'react-router-dom'

import { App } from './App'
import { AuthProvider } from './auth/AuthContext'
import { ApiError } from './api/client'

/*
 * Fonts ship with the bundle rather than being fetched from a font CDN at
 * runtime: the application must render identically on a locked-down corporate
 * network, and a third-party request per page load is not something a mail tool
 * should make. Only the Latin subsets are pulled in - the UI is German.
 *
 * Cormorant Garamond is the display face (page and panel titles, the brand);
 * Inter carries every working surface. Two roles, no more.
 */
import '@fontsource-variable/inter/wght.css'
import '@fontsource/cormorant-garamond/latin-500.css'
import '@fontsource/cormorant-garamond/latin-600.css'
import '@fontsource/cormorant-garamond/latin-700.css'

import './styles.css'

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      refetchOnWindowFocus: false,
      // Retrying an authorization failure only produces noise: the answer will
      // not change, and a 401 is already handled by the client's refresh logic.
      retry: (failureCount, error) => {
        if (error instanceof ApiError && error.status < 500) return false
        return failureCount < 2
      },
    },
    mutations: { retry: false },
  },
})

const container = document.getElementById('root')
if (!container) throw new Error('#root is missing from index.html')

createRoot(container).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AuthProvider>
          <App />
        </AuthProvider>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
)
