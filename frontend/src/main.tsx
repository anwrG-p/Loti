import React from 'react'
import ReactDOM from 'react-dom/client'
import '@fontsource/quicksand/600.css'
import '@fontsource/quicksand/700.css'
import '@fontsource/inter/400.css'
import '@fontsource/inter/500.css'
import '@fontsource/inter/600.css'
import './styles/tokens.css'
import { App } from './App'
import { followPurge } from './features/privacy/crossTabPurge'

for (const event of ['storage', 'pageshow', 'focus']) window.addEventListener(event, (e) => followPurge(e))
document.addEventListener('visibilitychange', (e) => followPurge(e))

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
