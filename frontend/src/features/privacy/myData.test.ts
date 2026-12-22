import { seedPair, auth, token } from '../../tests/seedPair'
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { TOKEN_KEY, UID_KEY, DELETE_KEY } from './identity'
import { collectMyData, deleteMyData, downloadServerData } from './myData'
import { tracker, TrialRecorder } from '../assessment/telemetry/tracker'
import { RECENT_ANOMALY_KEY } from '../loti/lotiContext'
import { httpCoachTransport } from '../loti/coachAdapter'
import { LOTI_SESSION_KEY, loadLotiSession, useLotiSession } from '../loti/lotiSession'
import { saveRun } from '../insights/sessionStore'
import { useGoalsStore } from '../insights/goals'
import { useDevicePrefs } from '../../state/devicePrefs'
import { getUserId } from '../assessment/tasks/taskSource'
import { followPurge, isStale, markPurged, PURGE_KEY } from './crossTabPurge'

const deleted = { deleted_events: 1, deleted_chat_turns: 0, deleted_files: 1 }

describe('myData server privacy operations', () => {
  beforeEach(() => {
    markPurged() // storage was cleared between tests: start each under its own mark
    vi.stubEnv('VITE_USE_MOCKS', 'false')
    seedPair('test-user-123')
  })

  afterEach(() => {
    tracker.resetConsent()
    tracker.clear()
    sessionStorage.clear()
    vi.unstubAllGlobals()
    vi.unstubAllEnvs()
    vi.restoreAllMocks()
    localStorage.clear()
    markPurged()
  })

  it('simultaneous first uses replace a legacy id with one registration', async () => {
    localStorage.removeItem(TOKEN_KEY)
    const request = vi.fn().mockResolvedValue(Response.json({ user_id: 'new-id', token }, { status: 201 }))
    vi.stubGlobal('fetch', request)
    expect(await Promise.all([getUserId(), getUserId()])).toEqual(['new-id', 'new-id'])
    expect(await getUserId()).toBe('new-id')
    expect(request).toHaveBeenCalledExactlyOnceWith('/v1/user/register', { method: 'POST' })
    expect(localStorage.getItem(TOKEN_KEY) === token).toBe(true)
  })

  it('keeps the pair after 503, including a late 401, until DELETE succeeds', async () => {
    const request = vi.fn()
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(Response.json(deleted))
    vi.stubGlobal('fetch', request)
    expect(await deleteMyData()).toBe(false)
    expect(await downloadServerData()).toBe(false)
    expect(localStorage.getItem(UID_KEY)).toBe('test-user-123')
    expect(localStorage.getItem(TOKEN_KEY) === token).toBe(true)
    expect(await deleteMyData()).toBe(true)
    for (const key of [UID_KEY, TOKEN_KEY, DELETE_KEY]) expect(localStorage.getItem(key)).toBeNull()
  })

  it('a device that never registered is cleared without calling the server', async () => {
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(UID_KEY)
    const request = vi.fn().mockRejectedValue(new TypeError('offline'))
    vi.stubGlobal('fetch', request)
    expect(await deleteMyData()).toBe(true)
    expect(request).not.toHaveBeenCalled()
  })

  it('blocked storage is never reported as deleted from the server', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    expect(await deleteMyData()).toBe(false)
  })

  it('after a failed delete nothing more is sent until the delete succeeds', async () => {
    tracker.grantConsent()
    tracker.setCoachConsent(true)
    const request = vi.fn().mockRejectedValue(new TypeError('offline'))
    vi.stubGlobal('fetch', request)
    expect(await deleteMyData()).toBe(false)
    request.mockClear()
    const rec = new TrialRecorder({ user_id: 'test-user-123', session_id: 's', task_id: 't', dimension: 'working_memory', voice_opt_in: false })
    rec.start(0)
    tracker.push(rec.finish({ correct: true }))
    await tracker.flush()
    expect(await httpCoachTransport('hi', { now: new Date(), hasGoalsThisYear: false, sessionsThisWeek: 0 })).toBeNull()
    expect(request).not.toHaveBeenCalled()
    request.mockResolvedValue(Response.json(deleted))
    expect(await deleteMyData()).toBe(true)
  })

  it('deleteMyData triggers server-side deletion when mocks are disabled', async () => {
    const fetchMock = vi.fn().mockResolvedValue(Response.json(deleted))
    vi.stubGlobal('fetch', fetchMock)

    await deleteMyData()

    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/v1/user/telemetry?user_id=test-user-123'),
      expect.objectContaining({ method: 'DELETE', ...auth }),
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
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(deleted)))
    expect(await deleteMyData()).toBe(true)
    expect(localStorage.getItem('aura_uid')).not.toBe('test-user-123')
  })

  it.each(['<html>index</html>', '{}', '{"deleted_events":0,"deleted_files":0}', JSON.stringify({ ...deleted, deleted_files: '1' })])(
    'preserves the id and local choices for an invalid 200 DELETE body %s', async (body) => {
      tracker.setCoachConsent(false)
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body)))
      expect(await deleteMyData()).toBe(false)
      expect(localStorage.getItem('aura_uid')).toBe('test-user-123')
      expect(tracker.getStatus().coachConsent).toBe('denied')
    },
  )

  it('clears a pure demo locally without creating an id or contacting the server', async () => {
    vi.stubEnv('VITE_USE_MOCKS', 'true')
    localStorage.clear()
    markPurged()
    vi.stubGlobal('fetch', vi.fn())
    tracker.setCoachConsent(true)
    expect(await deleteMyData()).toBe(true)
    expect(tracker.getStatus().coachConsent).toBe('pending')
    expect(localStorage.getItem('aura_uid')).toBeNull()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('purges the recent anomaly', async () => {
    sessionStorage.setItem(RECENT_ANOMALY_KEY, 'button_masher')
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(deleted)))
    expect(await deleteMyData()).toBe(true)
    expect(sessionStorage.getItem(RECENT_ANOMALY_KEY)).toBeNull()
  })

  it('waits for an outstanding write and blocks new sends until DELETE finishes', async () => {
    let finish!: (response: Response) => void
    const post = new Promise<Response>((resolve) => { finish = resolve })
    const request = vi.fn().mockReturnValueOnce(post).mockResolvedValue(Response.json(deleted))
    vi.stubGlobal('fetch', request)
    const rec = new TrialRecorder({ user_id: 'test-user-123', session_id: 's', task_id: 't', dimension: 'working_memory', voice_opt_in: false })
    tracker.grantConsent()
    rec.start(0)
    tracker.push(rec.finish({ correct: true }))
    const write = tracker.flush()
    const purge = deleteMyData()
    await Promise.resolve()
    expect.soft(request).toHaveBeenCalledTimes(1)
    rec.start(1)
    tracker.push(rec.finish({ correct: false }))
    finish(Response.json({ accepted: 1 }))
    await write
    await tracker.flush()
    expect(await purge).toBe(true)
    expect(request).toHaveBeenCalledTimes(2)
    expect(request.mock.calls[1]![1].method).toBe('DELETE')
    expect(tracker.getStatus().queuedCount).toBe(0)
  })

  it('waits for a coach turn in flight, and lets none start, until DELETE finishes', async () => {
    let answer!: (response: Response) => void
    const turn = new Promise<Response>((resolve) => { answer = resolve })
    const coach = vi.fn().mockReturnValue(turn)
    const request = vi.fn().mockResolvedValue(Response.json(deleted))
    vi.stubGlobal('fetch', request)
    tracker.setCoachConsent(true)
    const reply = httpCoachTransport('hello', { now: 0 } as never, [], coach)
    const purge = deleteMyData()
    await new Promise((resolve) => setTimeout(resolve))
    expect(request).not.toHaveBeenCalled()
    expect(await httpCoachTransport('second', { now: 0 } as never, [], coach)).toBeNull()
    expect(coach).toHaveBeenCalledTimes(1)
    answer(Response.json({ message: { text: 'hi' } }))
    await reply
    expect(await purge).toBe(true)
    expect(request).toHaveBeenCalledTimes(1)
  })

  const trial = (i = 0) => {
    const rec = new TrialRecorder({ user_id: 'test-user-123', session_id: 's', task_id: 't', dimension: 'working_memory', voice_opt_in: false })
    rec.start(i)
    return rec.finish({ correct: true })
  }
  it('401 discards the whole queue and ignores late answers from the old exercise', async () => {
    const request = vi.fn()
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(Response.json({ user_id: 'next', token }, { status: 201 }))
    vi.stubGlobal('fetch', request)
    tracker.push(trial())
    await downloadServerData()
    expect(tracker.getStatus().queuedCount).toBe(0)
    expect(localStorage.getItem(TOKEN_KEY)).toBeNull()
    expect(request).toHaveBeenCalledOnce()
    expect(await getUserId()).toBe('next')
    tracker.push(trial(1))
    expect(tracker.getStatus().queuedCount).toBe(0)
  })

  it('withdrawal stops both sends immediately, even on failure, and can be retried', async () => {
    tracker.grantConsent()
    tracker.setCoachConsent(true)
    tracker.push(trial())
    const request = vi.fn().mockRejectedValue(new TypeError('offline'))
    vi.stubGlobal('fetch', request)
    const off = { telemetry: false, coach: false }
    const saving = tracker.choose(off, '18_plus')
    expect(tracker.getStatus()).toMatchObject({ consent: 'denied', coachConsent: 'denied', queuedCount: 0 })
    tracker.flushBeacon()
    expect(await saving).toBe('failed')
    expect(request.mock.calls.map(([url]) => url)).toEqual(['/v1/user/consent', '/v1/user/consent'])
    request.mockImplementation(async () => Response.json({ age_band: '18_plus', purposes: off }))
    expect(await tracker.choose(off, '18_plus')).toBe('saved')
  })

  it.each(['telemetry', 'coach'])('403 revokes only %s', async (purpose) => {
    tracker.grantConsent()
    tracker.setCoachConsent(true)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ detail: { code: purpose + '_consent_required' } }, { status: 403 })))
    await downloadServerData()
    expect(tracker.getStatus()).toMatchObject({
      consent: purpose === 'telemetry' ? 'denied' : 'granted',
      coachConsent: purpose === 'coach' ? 'denied' : 'granted',
    })
  })

  // 40 n-back trials: enough for saveRun to score.
  const run = () => Array.from({ length: 40 }, (_, i) => {
    const e = trial(i)
    return { ...e, trial_index: i, response_time_ms: 800, error_flag: i % 10 === 0, trial_meta: { trial_type: i < 10 ? 'target' : 'standard', rule: 'position', stream: 'position' } }
  })
  const talk = { id: 'q', text: 'private', choices: [{ id: 'a', label: 'A' }] }

  it('a tab that slept through a purge sends nothing, writes nothing shared, and reloads', async () => {
    const restart = vi.fn()
    tracker.grantConsent()
    tracker.setCoachConsent(true)
    useLotiSession.getState().begin(talk)
    useGoalsStore.getState().setGoal('memory', 80)
    expect(saveRun(run())).toBe(true) // the same run does count in a current tab
    let finish!: (response: Response) => void
    const request = vi.fn().mockReturnValueOnce(new Promise<Response>((resolve) => { finish = resolve }))
    vi.stubGlobal('fetch', request)
    tracker.push(trial(0))
    tracker.push(trial(1))
    const sending = tracker.flush()
    followPurge(new StorageEvent('storage', { key: 'aura_uid', newValue: null }), restart)
    expect(restart).not.toHaveBeenCalled() // no purge happened

    // The purge, with no event delivered here, and what the other tab stored after it.
    localStorage.clear()
    markPurged()
    localStorage.setItem(PURGE_KEY, 'another-tab')
    const after = { ...localStorage }
    tracker.push(trial(2))
    finish(Response.json({ accepted: 2 })) // a late acknowledgement rewrites the queue
    await sending
    tracker.dropTask('t')
    window.dispatchEvent(new StorageEvent('storage', { key: 'synapsetwin_consent_v1', newValue: null }))
    tracker.setCoachConsent(true)
    tracker.grantConsent()
    tracker.flushBeacon()
    useGoalsStore.getState().setBase('memory', 50)
    useDevicePrefs.getState().setCvdSafe(true)
    await expect(getUserId()).rejects.toThrow()
    expect(saveRun(run())).toBe(false)
    expect(await httpCoachTransport('hello', { now: 0 } as never, [], request)).toBeNull()
    expect(await deleteMyData()).toBe(false)
    expect({ ...localStorage }).toEqual(after)
    expect(request).toHaveBeenCalledTimes(1)

    followPurge(new Event('focus'), restart)
    expect(restart).toHaveBeenCalledTimes(1)
    expect(sessionStorage.getItem(LOTI_SESSION_KEY)).toBeNull()
    expect({ ...localStorage }).toEqual(after)
  })

  it.each(['true', 'false'])('a purge (mocks %s) changes the mark before and after it clears, also when storage is full', async (mocks) => {
    vi.stubEnv('VITE_USE_MOCKS', mocks)
    vi.stubGlobal('fetch', vi.fn().mockImplementation(() => Promise.resolve(Response.json(deleted))))
    useGoalsStore.getState().setGoal('memory', 80)
    const marks: (string | null)[] = [localStorage.getItem(PURGE_KEY)]
    const clearGoals = useGoalsStore.getState().clearGoals
    useGoalsStore.setState({ clearGoals: () => { marks.push(localStorage.getItem(PURGE_KEY)); clearGoals() } })
    expect(await deleteMyData()).toBe(true)
    marks.push(localStorage.getItem(PURGE_KEY))
    expect(new Set(marks).size).toBe(3)
    expect(isStale()).toBe(false) // the tab that purged goes on
    useGoalsStore.setState({ clearGoals })

    const full = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('full') })
    markPurged(false)
    full.mockRestore()
    expect(isStale()).toBe(true)
  })

  it('a page left while the server answers makes this tab stale too', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(deleted)))
    expect(await deleteMyData(() => false)).toBe(true)
    expect(isStale()).toBe(true)
  })

  it('a second delete of the same data leaves what was stored after the first', async () => {
    let finish!: (response: Response) => void
    vi.stubGlobal('fetch', vi.fn().mockReturnValue(new Promise<Response>((resolve) => { finish = resolve })))
    const slow = deleteMyData()
    await new Promise((resolve) => setTimeout(resolve))
    localStorage.setItem(PURGE_KEY, 'another-tab')
    localStorage.setItem('aura_uid', 'new-user-456')
    finish(Response.json(deleted))
    expect(await slow).toBe(true)
    expect(localStorage.getItem('aura_uid')).toBe('new-user-456')
  })

  it('a restored or copied tab drops what it held from before a purge; without one it keeps it', async () => {
    useLotiSession.getState().begin(talk)
    sessionStorage.setItem('synapsetwin_recent_anomaly', 'button_masher')
    vi.resetModules()
    await import('./crossTabPurge')
    expect(loadLotiSession().current?.text).toBe('private')
    localStorage.setItem(PURGE_KEY, 'another-tab')
    vi.resetModules()
    await import('./crossTabPurge')
    expect(loadLotiSession().current).toBeNull()
    expect(sessionStorage.getItem('synapsetwin_recent_anomaly')).toBeNull()
  })

  it('works over plain http, where randomUUID is missing, and with storage unreadable', () => {
    vi.stubGlobal('crypto', { getRandomValues: (b: Uint8Array) => b.fill(7) })
    const before = localStorage.getItem(PURGE_KEY)
    markPurged()
    expect(localStorage.getItem(PURGE_KEY)).not.toBe(before)
    const blocked = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    expect(isStale()).toBe(false)
    blocked.mockRestore()
  })

  it('downloadServerData fetches /v1/user/export', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response('{"user_id": "test-user-123"}\n', {
        status: 200,
        headers: { 'Content-Type': 'application/x-ndjson' },
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    expect(JSON.stringify(collectMyData()).includes(token)).toBe(false)
    const success = await downloadServerData('test-user-123')
    expect(fetchMock.mock.calls.some(([url]) => url.includes(token))).toBe(false)
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/v1/user/export?user_id=test-user-123'), auth,
    )
    expect(success).toBe(true)
  })
})

