import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { takeToken } from './takeToken'
import { name } from './Brand'
import Router from './Router'

const token = takeToken()
document.title = name
createRoot(document.getElementById('root')!).render(
  <BrowserRouter><Router initialToken={token} /></BrowserRouter>,
)
