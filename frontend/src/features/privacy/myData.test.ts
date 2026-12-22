import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { deleteMyData, downloadServerData } from './myData'
import { tracker } from '../assessment/telemetry/tracker'

describe('myData server privacy operations', () => {
  beforeEach(() => {
    vi.stubEnv('VITE_USE_MOCKS', 'false')
    localStorage.setItem('aura_uid', 'test-user-123')
  })

  afterEach(() => {
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it('deleteMyData triggers server-side deletion when mocks are disabled', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('{"telemetry_removed": 1}', { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)

    await deleteMyData()

    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/v1/user/telemetry?user_id=test-user-123'),
      expect.objectContaining({ method: 'DELETE' }),
    )
    expect(tracker.getStatus().consent).toBe('pending')
  })

  it('deleteMyData keeps the user id and local data when the server DELETE fails', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 500 })))
    expect(await deleteMyData()).toBe(false)
    expect(localStorage.getItem('aura_uid')).toBe('test-user-123')
  })

  it('deleteMyData keeps the user id when the server is unreachable', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('offline')))
    expect(await deleteMyData()).toBe(false)
    expect(localStorage.getItem('aura_uid')).toBe('test-user-123')
  })

  it('deleteMyData forgets the user id after a successful server DELETE', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 200 })))
    expect(await deleteMyData()).toBe(true)
    expect(localStorage.getItem('aura_uid')).not.toBe('test-user-123')
  })

  it('downloadServerData fetches /v1/user/export', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response('{"user_id": "test-user-123"}\n', {
        status: 200,
        headers: { 'Content-Type': 'application/x-ndjson' },
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const success = await downloadServerData('test-user-123')
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/v1/user/export?user_id=test-user-123'),
    )
    expect(success).toBe(true)
  })
})

