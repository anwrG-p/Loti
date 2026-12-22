import { isStale } from '../../privacy/crossTabPurge'
import { hesitationJitter, nextErrorBurst } from './metrics'
import { eventProblem, type Dimension, type TelemetryEvent, type TrialMeta } from './types'

type TrialCtx = {
  user_id: string
  session_id: string
  task_id: string
  dimension: Dimension
  voice_opt_in: boolean
}

const MAX_RT_MS = 600_000 // server response_time_ms upper bound
// Into the server's [0, 600000]; NaN or ±Infinity (a broken clock or window) becomes 0.
const clampRt = (ms: number) => (Number.isFinite(ms) ? Math.min(MAX_RT_MS, Math.max(0, ms)) : 0)

type TrialResult = {
  correct: boolean
  score?: number
  windowMs?: number
  meta?: TrialMeta
  voice?: { voice_latency_ms: number | null; vocal_pace_hz: number | null }
}

// Builds one TelemetryEvent per trial from onset, input timestamps, and the committed response.
export class TrialRecorder {
  private ctx: TrialCtx
  private now: () => number
  private trial: { index: number; start: number; inputs: number[]; firstPress: number | null } | null =
    null
  private burst = 0

  constructor(ctx: TrialCtx, now = () => performance.now()) {
    this.ctx = ctx
    this.now = now
  }

  start(trialIndex: number): void {
    this.trial = { index: trialIndex, start: this.now(), inputs: [], firstPress: null }
  }

  // Every kind feeds hesitation jitter; only a key or pointer press sets keystroke latency.
  input(kind: 'key' | 'down' | 'move' = 'down'): void {
    const t = this.trial
    if (!t) return
    const now = this.now()
    t.inputs.push(now)
    if (kind !== 'move' && t.firstPress === null) t.firstPress = now
  }

  finish(r: TrialResult): TelemetryEvent {
    const t = this.trial
    if (!t) throw new Error('finish() without an active trial')
    this.trial = null
    this.burst = nextErrorBurst(this.burst, r.correct)
    const { voice_opt_in } = this.ctx
    return {
      user_id: this.ctx.user_id,
      session_id: this.ctx.session_id,
      task_id: this.ctx.task_id,
      trial_index: t.index,
      dimension: this.ctx.dimension,
      // Clamped to the server's bounds so one out-of-range value cannot get a whole batch rejected.
      score_norm: Math.min(1, Math.max(0, r.score ?? (r.correct ? 1 : 0))),
      response_time_ms: clampRt(r.windowMs ?? this.now() - t.start),
      error_flag: !r.correct,
      error_burst: this.burst,
      hesitation_jitter: hesitationJitter(t.inputs),
      keystroke_latency_ms: t.firstPress === null ? null : t.firstPress - t.start,
      trial_meta: { item_id: `${this.ctx.task_id}:${t.index}`, ...r.meta },
      voice_opt_in,
      // The server rejects voice fields without opt-in, so they are only attached when opted in.
      ...(voice_opt_in && r.voice ? r.voice : {}),
      client_ts: new Date().toISOString(),
    }
  }

  abort(): void {
    this.trial = null
  }
}

type StorageLike = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>

type TrackerOpts = {
  endpoint?: string
  flushMs?: number // base flush period, and the first retry delay before doubling
  maxBackoffMs?: number
  batchSize?: number
  maxBuffer?: number
  fetchFn?: (url: string, init?: RequestInit) => Promise<Response>
  beacon?: (url: string, data: Blob) => boolean
  storage?: StorageLike | null
}

// R3: pending = not asked yet (events are held on the device), granted = send, denied = keep nothing.
export type Consent = 'pending' | 'granted' | 'denied'

/* Consent per purpose (research #6), two separate choices of equal weight:
   - consent: "Save my answers to improve my training", the telemetry this tracker sends. Stored
     under the v1 key exactly as before, so a stored v1 'granted' still means purpose 1 granted.
   - coachConsent: "Let Loti use AI to reply", the coach LLM path. Its own key; absent (every v1
     device) means not chosen. It gates nothing in the tracker; the coach adapter reads it. */
export type ConsentPurpose = 'telemetry' | 'coach'

export type TrackerStatus = {
  isOnline: boolean
  queuedCount: number
  droppedCount: number
  maxCapacity: number
  consent: Consent
  coachConsent: Consent
}

const MAX_PER_REQUEST = 100 // server Batch max_length
// New key: events from the old UI queue have another shape and must never be resent.
const STORAGE_KEY = 'synapsetwin_telemetry_queue_v2'
const OLD_STORAGE_KEY = 'synapsetwin_telemetry_queue'
// Holds 'granted' or 'denied'; absent (or anything else) means pending.
const CONSENT_KEY = 'synapsetwin_consent_v1'
// Purpose 2 (the coach LLM): 'granted' or 'denied'; absent means not chosen.
const OLD_COACH_CONSENT_KEY = 'synapsetwin_consent_coach_v1'
const COACH_CONSENT_KEY = 'synapsetwin_consent_coach_v2'
// Same switch as taskSource. Importing it here would cycle through Stroop and useTimedTrials.
const usingMocks = () => import.meta.env.VITE_USE_MOCKS !== 'false'
// The privacy page's export and delete read these (features/privacy/myData.ts).
export { STORAGE_KEY as QUEUE_KEY, CONSENT_KEY, COACH_CONSENT_KEY }
const asConsent = (v: string | null | undefined): Consent =>
  v === 'granted' || v === 'denied' ? v : 'pending'

// Reading window.localStorage itself throws when site data is blocked.
function defaultStorage(): StorageLike | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage
  } catch {
    return null
  }
}

// The server answers {"accepted": n}; anything else (HTML, empty, malformed) is no acknowledgement.
async function acceptedCount(res: Response): Promise<number | null> {
  try {
    const body: unknown = await res.json()
    return typeof body === 'object' && body !== null && 'accepted' in body && typeof body.accepted === 'number'
      ? body.accepted
      : null
  } catch {
    return null
  }
}

// A throwing listener must not break push() (and so the trial loop) or a flush.
function safely(fn: () => void): void {
  try {
    fn()
  } catch (err) {
    console.error('telemetry: listener failed', err)
  }
}

// Buffers events and sends them in the background; push() never awaits the network.
// The buffer is mirrored to storage so pending events survive a reload.
// Consent gate (R3): only flush() and flushBeacon() send, and both return early unless consent is
// granted, so the timer, batch-size, online, pagehide and hidden paths all respect it.
export class Tracker {
  private endpoint: string
  private batchSize: number
  private maxBuffer: number
  private fetchFn: (url: string, init?: RequestInit) => Promise<Response>
  private beacon?: (url: string, data: Blob) => boolean
  private storage: StorageLike | null
  private buffer: TelemetryEvent[] = []
  private inFlight?: Promise<void>
  private deleting = false
  private isOnline = typeof navigator === 'undefined' ? true : navigator.onLine
  private droppedCount = 0
  private consent: Consent = 'pending'
  private coachConsent: Consent = 'pending'
  private clears = 0 // bumped by clear(), so an in-flight flush knows its batch was purged
  private status: TrackerStatus | null = null
  private listeners = new Set<() => void>()
  private eventListeners = new Set<(e: TelemetryEvent) => void>()
  private flushMs: number
  private maxBackoffMs: number
  private failures = 0 // consecutive failed flushes; drives the retry backoff
  private timer: ReturnType<typeof setTimeout> | undefined
  private destroyed = false
  private onPageHide = () => this.flushBeacon()
  // Mobile browsers often discard a backgrounded tab without firing pagehide; hidden is the last reliable signal.
  private onVisibility = () => {
    if (document.visibilityState === 'hidden') this.flushBeacon()
  }
  private onOnline = () => {
    this.isOnline = true
    this.failures = 0
    this.notify()
    void this.flush()
  }
  private onOffline = () => {
    this.isOnline = false
    this.notify()
  }
  // Another tab declined, purged (key removed) or accepted: this tab follows at once, so a tab
  // mid-exercise stops sending and stops rewriting the queue the other tab just cleared.
  // key null means that tab cleared all of storage.
  private onStorage = (e: StorageEvent) => {
    if (isStale()) return // a purge: this tab reloads, and what is stored now is not its to clear
    // While pending, the queue only disappears elsewhere through a purge (clear()); without this,
    // this tab would write its held, purged events back and send them after a later accept.
    // ponytail: while granted, tabs still share one queue key last-writer-wins, as before.
    const purged = this.store((s) => s.getItem(STORAGE_KEY)) == null
    if ((e.key === STORAGE_KEY || e.key === null) && this.consent === 'pending' && purged && this.buffer.length)
      this.clear()
    if (e.key === COACH_CONSENT_KEY || e.key === null) {
      const coach = asConsent(this.store((s) => s.getItem(COACH_CONSENT_KEY)))
      if (coach !== this.coachConsent) {
        this.coachConsent = coach
        this.notify()
      }
    }
    if (e.key !== CONSENT_KEY && e.key !== null) return
    const next = asConsent(this.store((s) => s.getItem(CONSENT_KEY)))
    if (next === this.consent) return
    this.consent = next
    this.schedule()
    if (next === 'granted') {
      this.notify() // getStatus() and subscribers see the new consent
      return void this.flush()
    }
    this.clear() // denied, or pending after a purge: drop what this tab held
  }

  constructor(opts: TrackerOpts = {}) {
    this.endpoint = opts.endpoint ?? '/v1/telemetry/event'
    this.batchSize = opts.batchSize ?? 20
    this.maxBuffer = opts.maxBuffer ?? 500
    this.fetchFn = opts.fetchFn ?? ((url, init) => fetch(url, init))
    this.beacon =
      opts.beacon ??
      (typeof navigator !== 'undefined' && navigator.sendBeacon
        ? navigator.sendBeacon.bind(navigator)
        : undefined)
    this.storage = opts.storage === undefined ? defaultStorage() : opts.storage
    this.flushMs = opts.flushMs ?? 2000
    this.maxBackoffMs = opts.maxBackoffMs ?? 60_000
    this.store((s) => s.removeItem(OLD_STORAGE_KEY))
    this.consent = asConsent(this.store((s) => s.getItem(CONSENT_KEY)))
    this.coachConsent = asConsent(this.store((s) => s.getItem(COACH_CONSENT_KEY)))
    this.store((s) => {
      // v1 could grant automatically on send. Only an explicit refusal survives migration.
      if (this.coachConsent === 'pending' && s.getItem(OLD_COACH_CONSENT_KEY) === 'denied') {
        this.coachConsent = 'denied'
        s.setItem(COACH_CONSENT_KEY, 'denied')
      }
      s.removeItem(OLD_COACH_CONSENT_KEY)
    })
    // Read before restoring: a restored full batch flushes at once, and only if granted.
    if (this.consent === 'denied') this.store((s) => s.removeItem(STORAGE_KEY))
    else this.add(this.restore())
    this.schedule()
    if (typeof window !== 'undefined') {
      window.addEventListener('pagehide', this.onPageHide)
      window.addEventListener('online', this.onOnline)
      window.addEventListener('offline', this.onOffline)
      window.addEventListener('storage', this.onStorage)
    }
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', this.onVisibility)
  }

  push(e: TelemetryEvent): void {
    const [valid] = this.validOnly([e])
    if (!valid) return this.notify() // dropped and counted; it was never recorded
    // Denied: nothing is kept for sending, so the event is dropped and counted. Listeners still
    // hear it, so results keep showing on this device.
    if (this.consent === 'denied') {
      this.droppedCount++
      this.notify()
    } else if (!usingMocks() && !isStale()) this.add([valid]) // demo trials must never enter a later real upload
    for (const l of this.eventListeners) safely(() => l(valid))
  }

  // The server rejects a whole batch over one bad event, so each bad one is dropped alone, logged
  // and counted, before it can take up to 99 good ones down with it.
  private validOnly(events: unknown[]): TelemetryEvent[] {
    return events.filter((e): e is TelemetryEvent => {
      const problem = eventProblem(e)
      if (problem === null) return true
      console.error(`telemetry: dropped an invalid event (${problem})`, e)
      this.droppedCount++
      return false
    })
  }

  // Every event, new or restored, enters here: cap, persist, notify, flush at batchSize.
  private add(events: TelemetryEvent[]): void {
    if (!events.length) return
    this.buffer.push(...events)
    const over = this.buffer.length - this.maxBuffer
    if (over > 0) {
      this.buffer.splice(0, over)
      this.droppedCount += over
    }
    this.changed()
    // While backing off, the retry timer alone decides when to try again.
    if (this.buffer.length >= this.batchSize && this.failures === 0) void this.flush()
  }

  private canSend(): boolean {
    return !usingMocks() && !this.deleting && this.consent === 'granted' && !isStale()
  }

  isDeleting(): boolean {
    return this.deleting
  }

  async pauseForDelete(): Promise<void> {
    if (this.deleting) throw new Error('Deletion already in progress')
    this.deleting = true
    await this.inFlight
  }

  resumeAfterDelete(): void {
    this.deleting = false
    this.schedule()
  }

  async flush(): Promise<void> {
    if (!this.canSend()) return
    if (this.inFlight) return // the running flush reschedules when it settles
    if (!this.buffer.length) return this.schedule()
    this.inFlight = this.sendBatch()
    try {
      await this.inFlight
    } finally {
      this.inFlight = undefined
      this.schedule()
    }
  }

  private async sendBatch(): Promise<void> {
    // Events stay in the buffer until acknowledged, so failures retry and overflow still drops the oldest.
    const batch = this.buffer.slice(0, MAX_PER_REQUEST)
    const clears = this.clears
    let settled = false // acknowledged or rejected for good: either way, no retry of this batch
    try {
      const res = await this.fetchFn(this.endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(batch),
      })
      // A 4xx (other than 408/429) will never succeed: the server rejects the whole batch, so drop it
      // rather than block the queue head. 5xx, 408, 429 and network errors retry.
      const rejected =
        res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429
      // A 2xx counts only when the body confirms every event: a static host or SPA fallback that
      // answers 200 with index.html must not make the tracker drop the batch.
      settled = rejected || (res.ok && (await acceptedCount(res)) === batch.length)
      // clear() ran meanwhile: the batch is already gone and must not count as dropped.
      if (clears !== this.clears) return
      if (rejected) {
        console.error(`telemetry: dropped ${batch.length} events (HTTP ${res.status})`)
        this.droppedCount += batch.length
      }
      if (settled) {
        const done = new Set(batch)
        this.buffer = this.buffer.filter((e) => !done.has(e))
        this.changed()
      }
    } catch {
      // offline: keep events for the next flush
    } finally {
      this.failures = settled ? 0 : this.failures + 1
    }
  }

  // One timer: the base period while healthy; after failures, exponential backoff with jitter
  // (2 s, 4 s, 8 s … capped at 60 s, each shortened by up to 20%) so a down API is not hammered.
  private schedule(): void {
    clearTimeout(this.timer)
    if (this.destroyed || !this.canSend()) return
    const delay =
      this.failures === 0
        ? this.flushMs
        : Math.min(this.maxBackoffMs, this.flushMs * 2 ** this.failures) * (1 - 0.2 * Math.random())
    this.timer = setTimeout(() => void this.flush(), delay)
  }

  flushBeacon(): void {
    if (!this.canSend()) return
    // sendBeacon returns true once queued, not delivered, and browsers do not check connectivity:
    // offline it would drop the buffer and its storage copy. Keep them for the next online flush.
    if (!this.isOnline) return
    // ponytail: without sendBeacon we fall back to a normal flush, which may not survive page unload.
    if (!this.beacon) return void this.flush()
    const kept: TelemetryEvent[] = []
    for (let i = 0; i < this.buffer.length; i += MAX_PER_REQUEST) {
      const chunk = this.buffer.slice(i, i + MAX_PER_REQUEST)
      const blob = new Blob([JSON.stringify(chunk)], { type: 'application/json' })
      if (!this.beacon(this.endpoint, blob)) kept.push(...chunk)
    }
    this.buffer = kept
    this.changed()
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener)
    return () => void this.listeners.delete(listener)
  }

  onEvent(listener: (e: TelemetryEvent) => void): () => void {
    this.eventListeners.add(listener)
    return () => void this.eventListeners.delete(listener)
  }

  // Same shape as the old UI queue's getStatus(). The object is reused until something changes,
  // so it is safe as a useSyncExternalStore snapshot.
  getStatus(): TrackerStatus {
    this.status ??= {
      isOnline: this.isOnline,
      queuedCount: this.buffer.length,
      droppedCount: this.droppedCount,
      maxCapacity: this.maxBuffer,
      consent: this.consent,
      coachConsent: this.coachConsent,
    }
    return this.status
  }

  /** Both purposes at once, as the consent step and the privacy page choose them: each true grants,
      each false declines (purpose 1 declined forgets the held answers, as denyConsent). */
  choose(choice: Record<ConsentPurpose, boolean>): void {
    this.setCoachConsent(choice.coach)
    if (choice.telemetry) this.grantConsent()
    else this.denyConsent()
  }

  /** Purpose 2 only: "Let Loti use AI to reply". Sends nothing by itself. */
  setCoachConsent(granted: boolean): void {
    this.coachConsent = granted ? 'granted' : 'denied'
    this.store((s) => s.setItem(COACH_CONSENT_KEY, this.coachConsent))
    this.notify()
  }

  grantConsent(): void {
    this.setConsent('granted')
    this.failures = 0
    void this.flush()
  }

  // Decline (R3): forget the held events; later pushes are dropped and counted (see push).
  denyConsent(): void {
    this.setConsent('denied')
    this.clear()
  }

  // Back to not asked, for both purposes: new events are held again, nothing is sent. Used by the
  // privacy purge.
  resetConsent(): void {
    this.coachConsent = 'pending'
    this.store((s) => s.removeItem(OLD_COACH_CONSENT_KEY))
    this.store((s) => s.removeItem(COACH_CONSENT_KEY))
    this.setConsent('pending')
  }

  private setConsent(c: Consent): void {
    this.consent = c
    this.store((s) => (c === 'pending' ? s.removeItem(CONSENT_KEY) : s.setItem(CONSENT_KEY, c)))
    this.schedule() // starts the timer when granted, stops it otherwise
    this.notify()
  }

  // An abandoned attempt (the baseline's pause, R3): drops that task's unsent events here and in
  // storage, so they never leave the device. Returns how many were dropped.
  // ponytail: a batch already in flight is not recalled (the baseline holds everything until consent).
  dropTask(taskId: string): number {
    const before = this.buffer.length
    this.buffer = this.buffer.filter((e) => e.task_id !== taskId)
    const dropped = before - this.buffer.length
    if (dropped) this.changed()
    return dropped
  }

  // Privacy purge: drops every pending event here and in storage. Returns how many were dropped.
  clear(): number {
    const cleared = this.buffer.length
    this.buffer = []
    this.droppedCount = 0
    this.clears++
    this.changed()
    return cleared
  }

  destroy(): void {
    this.destroyed = true
    clearTimeout(this.timer)
    if (typeof window !== 'undefined') {
      window.removeEventListener('pagehide', this.onPageHide)
      window.removeEventListener('online', this.onOnline)
      window.removeEventListener('offline', this.onOffline)
      window.removeEventListener('storage', this.onStorage)
    }
    if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', this.onVisibility)
  }

  // The buffer or counters changed: persist, then tell subscribers.
  private changed(): void {
    this.store((s) => {
      if (!this.buffer.length) return s.removeItem(STORAGE_KEY)
      try {
        s.setItem(STORAGE_KEY, JSON.stringify(this.buffer))
      } catch {
        // Quota full: drop the stale copy rather than resend already-sent events after a reload.
        s.removeItem(STORAGE_KEY)
      }
    })
    this.notify()
  }

  private notify(): void {
    this.status = null
    for (const l of this.listeners) safely(l)
  }

  private restore(): TelemetryEvent[] {
    const raw = this.store((s) => s.getItem(STORAGE_KEY))
    if (!raw) return []
    try {
      const parsed: unknown = JSON.parse(raw)
      // Demo trials queued before demo mode stopped queueing must not go out with real ones.
      const kept = Array.isArray(parsed) ? this.validOnly(parsed).filter((e) => !e.task_id.startsWith('mock-')) : []
      if (!kept.length) this.store((s) => s.removeItem(STORAGE_KEY))
      return kept
    } catch {
      return []
    }
  }

  // Storage can be missing, full or blocked; telemetry must never crash the page over it. A stale tab
  // (purged elsewhere) leaves it alone, or a late acknowledgement would write the old queue back.
  private store<T>(fn: (s: StorageLike) => T): T | undefined {
    if (!this.storage || isStale()) return undefined
    try {
      return fn(this.storage)
    } catch {
      return undefined // the in-memory buffer still works
    }
  }
}

export const tracker = new Tracker()
