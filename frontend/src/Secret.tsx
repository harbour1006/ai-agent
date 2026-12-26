import { useState } from 'react'
import { Alert, Button, Checkbox, Modal } from 'antd'
import { CopyOutlined } from '@ant-design/icons'
import s from './ApiKeys.module.css'

export default function Secret({ value, close, exercise, directory, financial }: { financial?: boolean; directory?: boolean; exercise?: boolean; value: string; close: () => void }) {
  const [saved, setSaved] = useState(false)
  const [feedback, setFeedback] = useState('')
  async function copy() {
    try { await navigator.clipboard.writeText(value); setFeedback('已复制，请妥善保管') }
    catch { setFeedback('无法访问剪贴板，请手动复制') }
  }
  return <Modal open title="签发成功" closable={false} maskClosable={false} keyboard={false} footer={null}>
    {exercise && <Alert type="info" message={financial ? '仅限本机模拟经营。该 Key 的余额和订单权限由企业策略决定。' : directory ? '测试 Key 仅限本机假上游，不可用于真实服务。' : '演练 Key 仅验证授权，暂不可调用。'} />}
    <Alert showIcon type="warning" message="明文仅展示一次，关闭或离开页面后无法找回。" />
    <code className={s.secret} data-testid="issued-key">{value}</code>
    <Button icon={<CopyOutlined />} onClick={copy}>复制 Key</Button> <span role="status">{feedback}</span>
    <div className={s.end}><Checkbox checked={saved} onChange={e => setSaved(e.target.checked)}>我已安全保存</Checkbox>
      <Button type="primary" disabled={!saved} onClick={close}>确认关闭</Button></div>
  </Modal>
}

