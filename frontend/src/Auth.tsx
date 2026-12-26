import { useRef, useState } from 'react'
import { ArrowRightOutlined, LockOutlined, SafetyCertificateOutlined, UserOutlined } from '@ant-design/icons'
import { Alert, Button, Form, Input } from 'antd'
import { Link } from 'react-router-dom'
import { api, ApiError, type User } from './api'
import { Brand, Core } from './Brand'
import styles from './App.module.css'

const labels = {
  login: '登录',
  activate: '激活账号',
  'reset-password': '重置密码',
  'change-password': '修改密码',
}

type Action = keyof typeof labels
type Fields = { activation_code?: string; login: string; current: string; password: string; confirmation: string }
const invalidLink = '链接无效、已过期或已使用，请联系管理员重新签发。'

function errorText(action: Action, error: unknown) {
  if (error instanceof ApiError && error.status < 500) {
    if (error.status === 429) return error.retryAfter
      ? `尝试次数过多，请在 ${error.retryAfter} 秒后重试。` : '尝试次数过多，请稍后重试。'
    if (error.status === 403) return '请求验证失败，请重试。'
    if (action === 'login') return '账号或密码错误，或账号不可用'
    if (error.code === 'incorrect_password') return '当前密码错误，请重试。'
    if (error.code === 'invalid_password') return '密码长度应为 12～128 个字符。'
    if (action === 'change-password') return '修改失败，请检查当前密码和新密码。'
    return invalidLink
  }
  return '暂时无法连接服务，请检查网络后重试。'
}

export function Auth({ action, token, notice, onDone }: {
  action: Action
  token?: string
  notice?: string
  onDone: (user: User | null, notice?: string) => void
}) {
  const login = action === 'login'
  const change = action === 'change-password'
  const missing = !login && !change && !token
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const submitting = useRef(false)
  async function submit({ login: account, current, password, activation_code }: Fields) {
    if (submitting.current || missing) return
    submitting.current = true
    setPending(true)
    setError('')
    try {
      const payload = login ? { login: account.trim(), password } : change
        ? { current_password: current, new_password: password } : { token, password, activation_code: activation_code?.trim() || undefined }
      const result = await api<User>(`/api/auth/${action}`, payload)
      onDone(login ? result : null, login ? undefined : `${labels[action]}成功，请重新登录。`)
    } catch (err) {
      setError(errorText(action, err))
    } finally {
      submitting.current = false
      setPending(false)
    }
  }
  const form = <div className={styles.form}>
    <h1>{login ? '欢迎登录' : labels[action]}</h1>
    <p>{login ? '使用平台账号进入工作区' : change ? '修改成功后，所有设备都需要重新登录。' : '请为你的平台账号设置新密码。'}</p>
    {notice && !error && <Alert type="success" showIcon message={notice} />}
    {(missing || error) && <Alert type="error" showIcon message={error || invalidLink} />}
    {!missing && <Form<Fields> layout="vertical" size="large" requiredMark={false} onFinish={submit} scrollToFirstError={{focus: true}}>
      {login && <Form.Item name="login" label="用户名或邮箱" rules={[{ required: true, whitespace: true, message: '请输入用户名或邮箱' }]}>
        <Input autoComplete="username" prefix={<UserOutlined />} placeholder="请输入用户名或邮箱" />
      </Form.Item>}
      {action === 'activate' && <Form.Item name="activation_code" label="首位租户管理员激活码" extra="仅首位管理员填写，由独立核验人员另行提供。普通邀请请留空。">
        <Input.Password autoComplete="off" maxLength={128} />
      </Form.Item>}
      {change && <Form.Item name="current" label="当前密码" rules={[{ required: true, message: '请输入当前密码' }]}>
        <Input.Password prefix={<LockOutlined />} autoComplete="current-password" placeholder="请输入当前密码" />
      </Form.Item>}
      <Form.Item name="password" label={login ? '密码' : '新密码'} rules={[
        { required: true, message: '请输入密码' },
        ...(login ? [] : [{ validator: async (_: unknown, v: string) => {
          if (v && ([...v].length < 12 || [...v].length > 128)) throw new Error('密码长度应为 12～128 个字符')
        }}]),
      ]}>
        <Input.Password prefix={<LockOutlined />} autoComplete={login ? 'current-password' : 'new-password'} placeholder={login ? '请输入密码' : '12～128 个字符'} />
      </Form.Item>
      {!login && <Form.Item name="confirmation" label="确认新密码" dependencies={['password']} rules={[
        { required: true, message: '请再次输入新密码' },
        ({getFieldValue}) => ({ validator: async (_, v) => {
          if (v && v !== getFieldValue('password')) throw new Error('两次输入的密码不一致')
        }}),
      ]}>
        <Input.Password prefix={<LockOutlined />} autoComplete="new-password" placeholder="请再次输入新密码" />
      </Form.Item>}
      <Button type="primary" htmlType="submit" block loading={pending} aria-label={labels[action]}>
        {labels[action]}<ArrowRightOutlined />
      </Button>
    </Form>}
    {!change && <footer>{login ? <><SafetyCertificateOutlined /> 忘记密码请联系管理员 · <Link to="/">返回官网</Link></> : <Link to="/login" replace>返回登录</Link>}</footer>}
  </div>
  return change ? <section className={styles.security}>{form}</section> : <main className={styles.auth}>
    <section className={styles.hero}>
      <Brand />
      <div className={styles.art}>
        <div className={styles.kicker}>MODEL API GATEWAY</div>
        <h2>大模型统一接入平台</h2>
        <Core />
      </div>
    </section>
    <section className={styles.paper}>{form}</section>
  </main>
}
