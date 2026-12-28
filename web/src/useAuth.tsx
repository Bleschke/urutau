// Autor: Matheus C. Pestana
import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { api, onAuthRequired } from './api'
import type { AuthRole } from './api'
import { hasStoredLang, LANGS, useLang } from './i18n'
import type { Lang } from './i18n'

type AuthState = {
  ready: boolean
  authRequired: boolean
  role: AuthRole
  canControl: boolean
  login: (password: string) => Promise<void>
  logout: () => Promise<void>
  refresh: () => Promise<void>
}

const Ctx = createContext<AuthState | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [ready, setReady] = useState(false)
  const [authRequired, setAuthRequired] = useState(false)
  const [role, setRole] = useState<AuthRole>(null)
  const { setLang } = useLang()
  // Aplica o idioma padrão do servidor na tela de login (antes de haver sessão),
  // só quem ainda não escolheu um idioma no navegador. /api/config exige auth,
  // então o default_lang viaja no /api/auth/me, que é aberto.
  const langDefaulted = useRef(false)
  const applyDefaultLang = useCallback(
    (d?: string) => {
      if (langDefaulted.current || hasStoredLang()) return
      if (d && LANGS.some((l) => l.id === d)) {
        langDefaulted.current = true
        setLang(d as Lang, false)
      }
    },
    [setLang],
  )

  const refresh = useCallback(async () => {
    try {
      const me = await api.authMe()
      setAuthRequired(me.auth_required)
      setRole(me.role)
      applyDefaultLang(me.default_lang)
    } catch {
      setAuthRequired(false)
      setRole(null)
    } finally {
      setReady(true)
    }
  }, [applyDefaultLang])

  useEffect(() => {
    refresh()
  }, [refresh])

  useEffect(() => onAuthRequired(() => setRole(null)), [])

  const login = useCallback(async (password: string) => {
    const r = await api.authLogin(password)
    setAuthRequired(r.auth_required)
    setRole(r.role)
  }, [])

  const logout = useCallback(async () => {
    await api.authLogout()
    setRole(null)
    await refresh()
  }, [refresh])

  const canControl = !authRequired || role === 'admin'
  const value: AuthState = { ready, authRequired, role, canControl, login, logout, refresh }

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useAuth(): AuthState {
  const v = useContext(Ctx)
  if (!v) throw new Error('useAuth fora do AuthProvider')
  return v
}
