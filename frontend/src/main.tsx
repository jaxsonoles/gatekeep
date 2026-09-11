import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { SessionProvider } from './lib/session'
import { PinGateProvider } from './lib/pin'
import { App } from './App'
import './styles/app.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <BrowserRouter>
      <SessionProvider>
        <PinGateProvider>
          <App />
        </PinGateProvider>
      </SessionProvider>
    </BrowserRouter>
  </StrictMode>,
)
