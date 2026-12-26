import { useState } from 'react'
import { App as AntApp, ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import App from './App'

export default function Workspace({ initialToken }: { initialToken?: string }) {
  const [client] = useState(() => new QueryClient())
  return (
  <ConfigProvider locale={zhCN} button={{ autoInsertSpace: false }} theme={{
    token: {
      colorPrimary: '#205ef6', colorText: '#142647', colorTextSecondary: '#60708b',
      colorBorder: '#d7dfef', fontFamily: 'inherit', borderRadius: 9,
    }, components: { Button: { controlHeight: 36 } },
  }}>
    <AntApp><QueryClientProvider client={client}>
      <App initialToken={initialToken} />
    </QueryClientProvider></AntApp>
  </ConfigProvider>
  )
}
