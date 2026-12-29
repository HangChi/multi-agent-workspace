import { apiClient } from './client'

/** API 端点封装（auth 部分，T025）。 */

export interface UserOut {
  id: string
  email: string
  role: 'admin' | 'member' | 'viewer'
  status: string
  mfa_enabled?: boolean
}

export interface TokenPair {
  access: string
  refresh: string
}

export interface RegisterRequest {
  email: string
  password: string
  invite_code: string
}

export interface LoginRequest {
  email: string
  password: string
  totp_code?: string
}

export interface AuthResponse {
  user: UserOut
  tokens: TokenPair
}

/** 注册（邀请码）。 */
export async function register(payload: RegisterRequest): Promise<AuthResponse> {
  const { data } = await apiClient.post<AuthResponse>('/auth/register', payload)
  return data
}

/** 登录。 */
export async function login(payload: LoginRequest): Promise<AuthResponse> {
  const { data } = await apiClient.post<AuthResponse>('/auth/login', payload)
  return data
}

/**
 * 刷新 token：refresh 在 HttpOnly cookie 里，所以**不能发空对象**。
 *
 * 后端的 body 是 `RefreshRequest | None`，`refresh_token` 为必填字段：
 * 传 `{}` 会被 FastAPI 判为校验失败直接 422（根本走不到读 cookie 的分支），
 * 表现为「登录成功、刷新页面就掉线」。必须不带 body 才是 cookie 分支。
 */
export async function refreshToken(): Promise<TokenPair> {
  const { data } = await apiClient.post<{ tokens: TokenPair }>('/auth/refresh')
  return data.tokens
}

/** 登出：服务端撤销 refresh 并清 cookie（同样不能带空 body，否则 422）。 */
export async function logout(): Promise<void> {
  await apiClient.post('/auth/logout')
}

/** 当前用户。 */
export async function fetchMe(): Promise<UserOut> {
  const { data } = await apiClient.get<UserOut>('/auth/me')
  return data
}

export interface ChangePasswordPayload {
  current_password: string
  new_password: string
}

/** 已登录用户自助修改密码（成功后返回新凭证对，旧会话全部失效）。 */
export async function changePassword(payload: ChangePasswordPayload): Promise<AuthResponse> {
  const { data } = await apiClient.post<AuthResponse>('/auth/password', payload)
  return data
}

export interface SsoConfig {
  enabled: boolean
  provider_name: string
}

export async function fetchSsoConfig(): Promise<SsoConfig> {
  const { data } = await apiClient.get<SsoConfig>('/auth/sso/config')
  return data
}

export async function fetchSsoAuthorizeUrl(
  redirectUri?: string
): Promise<{ authorize_url: string; state: string }> {
  const { data } = await apiClient.get<{ authorize_url: string; state: string }>(
    '/auth/sso/authorize',
    { params: redirectUri ? { redirect_uri: redirectUri } : undefined }
  )
  return data
}

export async function completeSsoCallback(payload: {
  code: string
  state: string
  redirect_uri?: string
}): Promise<AuthResponse> {
  const { data } = await apiClient.post<AuthResponse>('/auth/sso/callback', payload)
  return data
}

/** 签发 30 秒一次性 WebSocket 握手 Ticket，避免长效 JWT 出现在 WS 握手头或 URL。 */
export async function issueWsTicket(
  scope?: string
): Promise<{ ticket: string; expires_in: number }> {
  const { data } = await apiClient.post<{ ticket: string; expires_in: number }>(
    '/auth/ws-ticket',
    scope ? { scope } : {}
  )
  return data
}
