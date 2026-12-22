// crypto.randomUUID only exists in secure contexts (https, localhost); a plain-http LAN demo lacks it.
export function newId(): string {
  const c = globalThis.crypto
  if (typeof c?.randomUUID === 'function') return c.randomUUID()
  const bytes = new Uint8Array(16)
  if (typeof c?.getRandomValues === 'function') c.getRandomValues(bytes)
  // ponytail: Math.random ids are predictable; only reached with no Web Crypto at all.
  else for (let k = 0; k < bytes.length; k++) bytes[k] = Math.floor(Math.random() * 256)
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}
