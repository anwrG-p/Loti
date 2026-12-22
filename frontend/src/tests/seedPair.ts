import { TOKEN_KEY, UID_KEY } from '../features/privacy/identity'

export const token = 't'.repeat(43)
export const auth = { headers: { Authorization: `Bearer ${token}` } }

export function seedPair(id = 'u1') {
  localStorage.setItem(UID_KEY, id)
  localStorage.setItem(TOKEN_KEY, token)
}
