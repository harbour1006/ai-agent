import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { App as AntApp, ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import App, { takeToken } from './App'
import { name } from './Brand'

const token = takeToken()
document.title = name
const client = new QueryClient()
createRoot(document.getElementById('root')!).render(
  <ConfigProvider locale={zhCN} button={{ autoInsertSpace: false }} theme={{
    token: {
      colorPrimary: '#205ef6', colorText: '#142647', colorTextSecondary: '#60708b',
      colorBorder: '#d7dfef', fontFamily: 'inherit', borderRadius: 9,
    }, components: { Button: { controlHeight: 36 } },
  }}>
    <AntApp><QueryClientProvider client={client}>
      <BrowserRouter><App initialToken={token} /></BrowserRouter>
    </QueryClientProvider></AntApp>
  </ConfigProvider>,
)
