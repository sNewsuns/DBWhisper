import type { Settings } from './types'

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  const response = await fetch(path, { ...options, headers })
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: `请求失败 (${response.status})` }))
    throw new Error(body.detail || `请求失败 (${response.status})`)
  }
  return response.json() as Promise<T>
}

export async function uploadFile<T>(path: string, data: FormData): Promise<T> {
  const response = await fetch(path, { method: 'POST', body: data })
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: '上传失败' }))
    throw new Error(body.detail || '上传失败')
  }
  return response.json() as Promise<T>
}

export const createSessionId = () => crypto.randomUUID()
export const defaultModel = (settings: Settings) => settings.default_model || settings.model_name || '默认模型'
