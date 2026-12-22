import { newId } from '../../../utils/newId'
import { usingMocks } from '../../privacy/identity'
import { tracker } from '../telemetry/tracker'
export { usingMocks, getUserId, forgetUserId, UID_KEY } from '../../privacy/identity'
import { useDevicePrefs } from '../../../state/devicePrefs'
import type { Dimension, SchemaType, StroopParams, TaskPayload } from '../telemetry/types'
import fixtures from './fixtures.json'
import { toCvdSafe } from './Stroop'

type FetchFn = (url: string, init?: RequestInit) => Promise<Response>

const FIXTURES = fixtures as TaskPayload[]
// Every schema the UI can play; `satisfies` makes a schema added to the union fail to compile here.
const SCHEMA_TYPES = Object.keys({
  n_back: true,
  stroop: true,
  matrix: true,
  mental_rotation: true,
  relational: true,
  tower: true,
  ufov: true,
  mst: true,
  stop_signal: true,
  pal: true,
  flanker: true,
} satisfies Record<SchemaType, true>) as readonly SchemaType[]
const DIMENSIONS: readonly Dimension[] = [
  'working_memory',
  'pattern_induction',
  'executive_function',
  'spatial_orientation',
  'processing_speed',
  'episodic_memory',
]
// 48 so `${task_id}:${trial_index}` (trial_meta.item_id) fits the server's 64-char meta string limit.
const TASK_ID = /^[\w:.-]{1,48}$/

// Envelope check only: a payload the telemetry server would reject never starts a task.
// ponytail: params is only checked to be an object; a malformed shape is caught by SkipOnError.
function validTask(x: unknown): x is TaskPayload {
  if (typeof x !== 'object' || x === null) return false
  const t = x as Record<string, unknown>
  return (
    SCHEMA_TYPES.includes(t.schema_type as SchemaType) &&
    DIMENSIONS.includes(t.dimension as Dimension) &&
    typeof t.task_id === 'string' &&
    TASK_ID.test(t.task_id) &&
    typeof t.params === 'object' &&
    t.params !== null
  )
}

// Both entry points share the page-load session, so their attempts share a counter.
let attemptCount = 0
export const nextAttempt = () => attemptCount++

// GET /v1/tasks/next (Member 5). In mock mode it returns the fixture for `schemaType`, else
// fixtures[seq % length]. Real mode uses the optional schema filter and replays requests
// with the same sessionId and seq.
// `inks: 'cvd_safe'` (default: Settings' "Colour-blind friendly colours") asks for the colour-blind
// friendly Stroop inks: real mode sends inks=cvd_safe, and a classic Stroop block that still comes
// back (mock mode, or a server that ignored it) is converted on the device (toCvdSafe).
export async function fetchNextTask(
  userId: string,
  seq = 0,
  opts: {
    schemaType?: SchemaType
    sessionId?: string
    fetchFn?: FetchFn
    inks?: 'cvd_safe' | 'classic'
  } = {},
): Promise<TaskPayload> {
  const cvd = (opts.inks ?? (useDevicePrefs.getState().cvdSafe ? 'cvd_safe' : 'classic')) === 'cvd_safe'
  const inks = (task: TaskPayload): TaskPayload =>
    cvd && task.schema_type === 'stroop' ? { ...task, params: toCvdSafe(task.params as StroopParams) } : task
  if (usingMocks()) {
    const task =
      FIXTURES.find((f) => f.schema_type === opts.schemaType) ?? FIXTURES[seq % FIXTURES.length]
    if (!task) throw new Error(`no task fixture for seq ${seq}`)
    return inks(task)
  }
  const base = `/v1/tasks/next?user_id=${encodeURIComponent(userId)}${cvd ? '&inks=cvd_safe' : ''}`
  const extras: string[] = []
  if (opts.schemaType) extras.push(`schema_type=${encodeURIComponent(opts.schemaType)}`)
  if (opts.sessionId) extras.push(`session_id=${encodeURIComponent(opts.sessionId)}`)
  if (seq > 0 || opts.sessionId) extras.push(`seq=${seq}`)

  const res = await tracker.request(userId, extras.length > 0 ? `${base}&${extras.join('&')}` : base, {}, opts.fetchFn)
  if (!res.ok) {
    if (res.status === 413) throw new Error('GET /v1/tasks/next failed: HTTP 413 (telemetry too large)')
    if (res.status === 422) throw new Error('GET /v1/tasks/next failed: HTTP 422 (invalid parameters)')
    if (res.status === 429) {
      const retryAfter = res.headers?.get?.('Retry-After')
      throw new Error(`GET /v1/tasks/next failed: HTTP 429 (rate limited${retryAfter ? `, retry after ${retryAfter}s` : ''})`)
    }
    if (res.status === 501) throw new Error('GET /v1/tasks/next failed: HTTP 501 (not implemented)')
    if (res.status === 503) throw new Error('GET /v1/tasks/next failed: HTTP 503')
    throw new Error(`GET /v1/tasks/next failed: HTTP ${res.status}`)
  }
  const task: unknown = await res.json()
  if (!validTask(task)) throw new Error('GET /v1/tasks/next returned an invalid task payload')
  return inks(task)
}

export { newId }
