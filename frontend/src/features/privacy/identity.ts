import { newId } from '../../utils/newId'
import { isStale, writeShared } from './crossTabPurge'

export const usingMocks = () => import.meta.env.VITE_USE_MOCKS !== 'false'
export const UID_KEY = 'aura_uid'
export const TOKEN_KEY = 'aura_token'
export const DELETE_KEY = 'aura_delete_pending'
/** The age band of a refusal the server has not confirmed yet; the tracker sends it again. */
export const WITHDRAW_KEY = 'aura_withdraw_pending'
const UID = /^[A-Za-z0-9_-]{1,64}$/
const TOKEN = /^[A-Za-z0-9_-]{43}$/

// Used only when storage is unavailable or this tab is stale, so the id is still stable for the page load.
let memoryUserId: string | null = null

// Anonymous per-browser id.
function mockId(): string {
  if (isStale()) return (memoryUserId ??= newId()) // about to reload: never touch the ids after the purge
  try {
    const existing = localStorage.getItem(UID_KEY)
    // A tampered or legacy value would get every telemetry event rejected, so replace it.
    if (existing && UID.test(existing)) return existing
    const id = newId()
    writeShared(UID_KEY, id)
    return id
  } catch {
    return (memoryUserId ??= newId())
  }
}

export function forgetUserId(): void {
  memoryUserId = null
  if (isStale()) return
  try {
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(UID_KEY)
    localStorage.removeItem(DELETE_KEY)
    localStorage.removeItem(WITHDRAW_KEY)
  } catch {
    // storage blocked: nothing was stored
  }
}

export function registeredId(): string | null {
  if (isStale()) return null
  try {
    const id = localStorage.getItem(UID_KEY)
    return id && UID.test(id) && TOKEN.test(localStorage.getItem(TOKEN_KEY) ?? '') ? id : null
  } catch {
    return null
  }
}

/** The user asked for deletion and the server has not confirmed it: send nothing more until it does. */
export function deletePending(): boolean {
  const id = usingMocks() ? null : registeredId()
  return id !== null && localStorage.getItem(DELETE_KEY) === id
}

async function register(): Promise<string> {
  const existing = registeredId()
  if (existing) return existing
  if (isStale()) throw new Error('Data was deleted.')
  const res = await fetch('/v1/user/register', { method: 'POST' })
  if (res.status !== 201) throw new Error('Could not register this device.')
  const { user_id, token } = await res.json().catch(() => ({}))
  if (typeof user_id !== 'string' || !UID.test(user_id) || user_id === token || typeof token !== 'string' || !TOKEN.test(token))
    throw new Error('Invalid registration response.')
  // On plain HTTP Web Locks may be unavailable. Adopt a pair saved while we waited.
  const saved = registeredId()
  if (saved) return saved
  if (isStale()) throw new Error('Data was deleted.')
  localStorage.removeItem(TOKEN_KEY)
  writeShared(UID_KEY, user_id)
  writeShared(TOKEN_KEY, token)
  return user_id
}

let registering: Promise<string> | undefined

export async function getUserId(): Promise<string> {
  if (usingMocks()) return mockId()
  const id = registeredId()
  if (id) return id
  registering ??= Promise.resolve(navigator.locks ? navigator.locks.request(UID_KEY, register) : register())
    .finally(() => { registering = undefined })
  return registering
}
