import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { X, Pause } from 'lucide-react'
import { getDimensionsByPreset, DIMENSION_PRESETS } from '../config/dimensions'
import type { DimensionConfig, TaskSchemaType } from '../types'
import { useAppStore } from '../state/useAppStore'
import { useDevicePrefs } from '../state/devicePrefs'
import { ExerciseHost } from '../features/assessment/ExerciseHost'
import { nextAttempt } from '../features/assessment/tasks/taskSource'
import { EXERCISE_NAME } from '../features/assessment/names'
import { adaptTaskForDifficulty } from '../features/assessment/tasks/taskDifficulty'
import { tracker } from '../features/assessment/telemetry/tracker'
import type { TelemetryEvent } from '../features/assessment/telemetry/types'
import { saveRun } from '../features/insights/sessionStore'
import { countsToward } from '../features/insights/taskScores'
import { Loti } from '../components/features/characters'
import { useJudgeMode } from '../components/layout/judgeMode'
import { Button } from '../components/ui/Button'

type Stage = 'running' | 'paused-blur' | 'completed' | 'error'

const MAX_EVENTS = 50 // judge table rows kept; counts and metrics cover the whole run

const ICON = { strokeWidth: 1.75, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': true } as const
const QUIET_LINK =
  'focus-ring inline-flex min-h-11 items-center rounded-sm text-sm font-medium text-brand underline underline-offset-4'

// Judge inspector (R6): the block's real tracker events, newest first.
function EventsTable({ events }: { events: readonly TelemetryEvent[] }) {
  return (
    <div role="region" aria-label="Events, scrollable" tabIndex={0} className="focus-ring w-full overflow-x-auto">
      <table aria-label="Recorded trial telemetry events table" className="w-full text-start border-collapse text-xs font-mono-tabular">
        <thead>
          <tr className="border-b-2 border-border-strong text-ink-muted">
            <th scope="col" className="py-1.5 pe-2 text-start">Trial</th>
            <th scope="col" className="py-1.5 px-2 text-start">Dimension</th>
            <th scope="col" className="py-1.5 px-2 text-start">Score</th>
            <th scope="col" className="py-1.5 px-2 text-start">RT</th>
            <th scope="col" className="py-1.5 ps-2 text-start">Error</th>
          </tr>
        </thead>
        <tbody className="divide-y border-border">
          {events.map((ev, i) => (
            <tr key={`${ev.task_id}-${ev.trial_index}-${i}`} className="text-ink">
              <td className="py-1.5 pe-2 font-bold">#{ev.trial_index}</td>
              <td className="py-1.5 px-2">{ev.dimension}</td>
              <td className="py-1.5 px-2">{ev.score_norm.toFixed(2)}</td>
              <td className="py-1.5 px-2">{Math.round(ev.response_time_ms)} ms</td>
              <td className="py-1.5 ps-2">{ev.error_flag ? 'yes' : 'no'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/* One exercise outside the baseline (reached from /train's Start links). The user sees the exercise,
   Pause and Exit; then one honest result line and "Back to Train". A completed run is saved as a
   session the same way the baseline saves one (R5, gap FE-02), so training reaches the dashboard.
   Everything technical (the events table, the stage, preset and dimension switchers) exists only in
   judge mode (R6). */
export default function TaskRunnerPage() {
  const { dimId } = useParams<{ dimId: string }>()
  const [searchParams, setSearchParams] = useSearchParams()
  const navigate = useNavigate()
  const judge = useJudgeMode()
  const { theme, toggleTheme, dimensionPreset, setDimensionPreset } = useAppStore()
  const difficulty = useDevicePrefs((s) => s.difficulty)

  const activeDimensions = useMemo(() => getDimensionsByPreset(dimensionPreset), [dimensionPreset])

  const currentDim: DimensionConfig = useMemo(
    () =>
      activeDimensions.find((d) => d.id === dimId) ??
      activeDimensions.find((d) => d.id === 'episodic_pattern_separation') ??
      activeDimensions[0]!,
    [activeDimensions, dimId],
  )

  // R2: ?schema= picks the exercise when the dimension has it, else its first schema type.
  // ?schema=loti (Train's "Loti picks") names none: the server picks from all of them.
  const schemaParam = searchParams.get('schema')
  const schemaType =
    schemaParam === 'loti'
      ? undefined
      : currentDim.schemaTypes.find((s) => s === schemaParam) ?? currentDim.schemaTypes[0] ?? 'n_back'
  const [pickedSchema, setPickedSchema] = useState<TaskSchemaType>()
  // The exercise a restart must keep: Resume after "Loti picks" replays the one that was paused.
  const [keptSchema, setKeptSchema] = useState<TaskSchemaType>()
  const shownSchema = schemaType ?? pickedSchema ?? keptSchema
  const name = shownSchema ? EXERCISE_NAME[shownSchema] : 'Loti picks'

  const [stage, setStage] = useState<Stage>('running')
  // Bumped on every (re)start, so ExerciseHost fetches a fresh task (R3).
  const [attempt, setAttempt] = useState(nextAttempt)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  // The exercise reached its end card: the block is finished and only waits for Continue.
  const [blockEnded, setBlockEnded] = useState(false)
  // Begin was pressed: Pause shows only while the block runs (Begin to the end card), so the
  // instruction screen keeps Begin plus Exit and the end card Continue plus Exit (rule 14).
  const [blockStarted, setBlockStarted] = useState(false)
  const [showTable, setShowTable] = useState(false)
  // Every event of the current run, from the tracker (R5). A new task (a start, a resume, another
  // dimension) and a pause both start it over, so a discarded attempt is never scored or shown.
  // ponytail: copied per event; a block is tens of trials, so the O(n) append is fine.
  const [runEvents, setRunEvents] = useState<TelemetryEvent[]>([])
  const taskId = useRef<string | null>(null)
  const saved = useRef(false)
  const [savedRun, setSavedRun] = useState(false)

  useEffect(() => tracker.onEvent((e) => setRunEvents((prev) => [...prev, e])), [])

  const onTask = useCallback((id: string, schema: TaskSchemaType) => {
    taskId.current = id
    setPickedSchema(schema)
    saved.current = false
    setSavedRun(false)
    setRunEvents([])
  }, [])

  // N-back logs one event per stream; only its rule-stream event (the trial's verdict, R16) counts.
  const totals = useMemo(
    () =>
      runEvents.filter(countsToward).reduce(
        (t, e) => ({ n: t.n + 1, rtSum: t.rtSum + e.response_time_ms, errors: t.errors + (e.error_flag ? 1 : 0) }),
        { n: 0, rtSum: 0, errors: 0 },
      ),
    [runEvents],
  )
  const tableEvents = useMemo(() => runEvents.slice(-MAX_EVENTS).reverse(), [runEvents])

  // Detect keyboard / button masher anomaly in this run (rapid RT < 220ms + errors)
  const isButtonMasher = useMemo(() => {
    const valid = runEvents.filter(countsToward)
    if (valid.length < 3) return false
    const avgRt = valid.reduce((s, e) => s + e.response_time_ms, 0) / valid.length
    const errors = valid.filter((e) => e.error_flag).length
    const rapidErrors = valid.filter((e) => e.response_time_ms > 0 && e.response_time_ms < 220 && e.error_flag).length
    return (rapidErrors >= 2 && rapidErrors / valid.length >= 0.25) || (avgRt < 220 && errors > 0)
  }, [runEvents])

  // Start a new block. A load retry below keeps the current attempt.
  const run = useCallback((keep?: TaskSchemaType) => {
    setAttempt(nextAttempt())
    setKeptSchema(keep)
    setPickedSchema(undefined)
    setBlockEnded(false)
    setBlockStarted(false)
    setStage('running')
  }, [])
  // Reset on navigation so the summary never pairs the old block's totals with a new exercise.
  const selection = `${currentDim.id}/${schemaType ?? 'loti'}`
  const [blockSelection, setBlockSelection] = useState(selection)
  if (blockSelection !== selection) {
    setBlockSelection(selection)
    setRunEvents([])
    run()
  }
  const handleBlockEnd = useCallback(() => setBlockEnded(true), [])
  const handleBlockStart = useCallback(() => setBlockStarted(true), [])
  // The result screen. Only a run that reached its end card is saved, once, and only its own
  // task's events (like BaselinePage); a judge jump mid-run shows the summary without saving.
  const complete = useCallback(() => {
    if (blockEnded && !saved.current && taskId.current) {
      saved.current = true
      setSavedRun(saveRun(runEvents, [taskId.current]))
    }
    if (isButtonMasher) {
      try {
        sessionStorage.setItem('synapsetwin_recent_anomaly', 'button_masher')
      } catch {}
    }
    setStage('completed')
  }, [blockEnded, isButtonMasher, runEvents])
  // Pausing discards the running block and its events (R3); a finished one completes instead.
  const pause = useCallback(() => {
    if (blockEnded) return complete()
    setRunEvents([])
    setStage('paused-blur')
  }, [blockEnded, complete])
  const handleError = useCallback((msg: string) => {
    setErrorMsg(msg)
    setBlockEnded(false)
    setBlockStarted(false)
    setStage('error')
  }, [])

  // Tab blur pauses, and the pause unmounts the exercise (R3).
  useEffect(() => {
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden' && stage === 'running') pause()
    }
    document.addEventListener('visibilitychange', handleVisibilityChange)
    return () => document.removeEventListener('visibilitychange', handleVisibilityChange)
  }, [stage, pause])

  // R4: the exercise owns its answer keys; the page only maps Escape to pause.
  useEffect(() => {
    if (stage !== 'running') return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        pause()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [stage, pause])

  const result =
    totals.n === 0
      ? 'No answers this time.'
      : `Accuracy ${Math.round(((totals.n - totals.errors) / totals.n) * 100)}% · ${Math.round(totals.rtSum / totals.n)} ms.`

  const backToTrain = (
    <Link to="/train" className={QUIET_LINK}>
      Back to Train
    </Link>
  )

  return (
    <div className="w-full flex-1 flex flex-col justify-between">
      {stage === 'running' && (
        <div className="flex-1 flex flex-col gap-4 w-full max-w-2xl mx-auto pt-2">
          <h1 className="sr-only">{name}</h1>
          <div className="flex items-center justify-between gap-3">
            <Link
              to="/train"
              className="focus-ring inline-flex min-h-11 items-center gap-1.5 rounded-md px-2 text-sm font-medium text-ink-muted no-underline hover:text-ink"
            >
              <X size={20} {...ICON} />
              Exit
            </Link>
            {judge && <span className="font-mono-tabular text-xs text-ink-muted">Recorded: {totals.n}</span>}
            {blockStarted && !blockEnded && (
              <Button variant="ghost" size="sm" onClick={pause} aria-label="Pause trial" leftIcon={<Pause size={16} {...ICON} />}>
                Pause
              </Button>
            )}
          </div>

          <ExerciseHost
            schemaType={schemaType ?? keptSchema}
            attempt={attempt}
            prepare={(t) => adaptTaskForDifficulty(t, difficulty)}
            onDone={complete}
            onTask={onTask}
            onBlockEnd={handleBlockEnd}
            onBlockStart={handleBlockStart}
            onError={handleError}
          />
        </div>
      )}

      {/* Paused: the exercise is unmounted; Resume starts a new task (R3). */}
      {stage === 'paused-blur' && (
        <div className="mx-auto my-auto flex max-w-md flex-col items-center gap-4 py-8 text-center">
          <h1 className="font-display text-2xl font-bold text-ink">Paused</h1>
          <p className="text-ink">This exercise will start again from the top.</p>
          <Button size="lg" onClick={() => run(shownSchema)} autoFocus>
            Resume
          </Button>
          {backToTrain}
        </div>
      )}

      {/* One honest line (no fixed success claim) and one button. */}
      {stage === 'completed' && (
        <div className="mx-auto my-auto flex max-w-md flex-col items-center gap-4 py-8 text-center">
          <Loti pose={isButtonMasher ? 'think' : totals.n > 0 ? 'happy' : 'idle'} size="md" />
          <h1 className="font-display text-3xl font-bold text-ink">{name}</h1>
          <p className="text-lg text-ink tabular-nums">
            {result}
            {savedRun && ' Added to your progress.'}
          </p>

          {isButtonMasher && (
            <div className="rounded-xl border border-amber-300 bg-amber-50 dark:border-amber-700/50 dark:bg-amber-950/30 p-4 text-center max-w-sm flex flex-col gap-1.5 my-1">
              <span className="text-xs uppercase tracking-wider font-semibold text-amber-800 dark:text-amber-200">
                Rapid Tapping Detected
              </span>
              <p className="text-sm text-amber-900 dark:text-amber-100">
                We noticed very fast taps with some misses. Take a calm breath! This round tells us less about what you can do.
              </p>
            </div>
          )}

          <div className="flex flex-col sm:flex-row items-center gap-3">
            <Button size="lg" onClick={() => navigate('/train')} autoFocus>
              Back to Train
            </Button>
            {isButtonMasher && (
              <Button variant="secondary" size="lg" onClick={() => navigate('/coach')}>
                Talk to Loti
              </Button>
            )}
          </div>
        </div>
      )}

      {/* Error: a plain line for the user; the real message only for judges. */}
      {stage === 'error' && (
        <div role="alert" className="mx-auto my-auto flex max-w-md flex-col items-center gap-4 py-8 text-center">
          <h1 className="font-display text-2xl font-bold text-ink">This exercise didn't load.</h1>
          <p className="text-ink">Check your connection and try again.</p>
          {judge && errorMsg && <p className="font-mono-tabular text-xs text-ink-muted break-words">{errorMsg}</p>}
          {/* A failed load repeats its request; a task that loaded and then broke is replaced. */}
          <Button size="lg" onClick={() => (pickedSchema ? run(shownSchema) : setStage('running'))}>
            Try again
          </Button>
          {backToTrain}
        </div>
      )}

      {/* R6: evaluator controls only with ?judge=1. */}
      {judge && (
        <aside aria-label="Evaluator controls" className="pt-2 mt-auto border-t border-border text-xs text-ink-muted">
          <div className="flex flex-wrap items-center gap-1.5 pt-2">
            {/* Through pause(), like a real tab switch: a finished block completes, never replays. */}
            <Button variant="secondary" size="sm" onClick={pause}>
              Simulate Tab-Blur Pause
            </Button>
            <Button variant="secondary" size="sm" onClick={complete}>
              Fast-Forward to Summary
            </Button>
            <Button variant="secondary" size="sm" aria-pressed={showTable} onClick={() => setShowTable((p) => !p)}>
              {showTable ? 'Hide Telemetry' : 'View Telemetry as Table'}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              onClick={toggleTheme}
              aria-label={theme === 'light' ? 'Switch to Dark (Night Lab)' : 'Switch to Light (Playful Lab)'}
            >
              {theme === 'light' ? 'Dark (Night Lab)' : 'Light (Playful Lab)'}
            </Button>

            {/* R2: one button per schema type of the current dimension */}
            <div role="group" aria-label="Exercise for this dimension" className="flex flex-wrap items-center gap-1">
              {currentDim.schemaTypes.map((s) => (
                <Button
                  key={s}
                  size="sm"
                  variant={s === schemaType ? 'primary' : 'secondary'}
                  aria-pressed={s === schemaType}
                  onClick={() => {
                    setSearchParams((prev) => {
                      const next = new URLSearchParams(prev)
                      next.set('schema', s)
                      return next
                    })
                    if (s === schemaType) run()
                  }}
                >
                  Exercise: {s}
                </Button>
              ))}
            </div>

            <div role="group" aria-label="Cognitive dimension preset" className="flex flex-wrap items-center gap-1">
              {DIMENSION_PRESETS.map((item) => {
                const active = dimensionPreset === item.key
                return (
                  <Button
                    key={item.key}
                    size="sm"
                    variant={active ? 'primary' : 'secondary'}
                    aria-pressed={active}
                    onClick={() => setDimensionPreset(item.key)}
                  >
                    {item.label}
                  </Button>
                )
              })}
            </div>

            <div role="group" aria-label="Task runner stage switcher" className="flex flex-wrap items-center gap-1">
              {(
                [
                  { id: 'running', label: 'Active' },
                  { id: 'paused-blur', label: 'Paused' },
                  { id: 'completed', label: 'Block Summary' },
                ] as const
              ).map((st) => (
                <Button
                  key={st.id}
                  size="sm"
                  variant={stage === st.id ? 'primary' : 'secondary'}
                  aria-pressed={stage === st.id}
                  onClick={() => (st.id === 'running' ? run() : st.id === 'paused-blur' ? pause() : complete())}
                >
                  {st.label}
                </Button>
              ))}
            </div>

            <div role="group" aria-label="Switch active task runner dimension" className="flex flex-wrap items-center gap-1">
              {activeDimensions.map((dim) => {
                const isCurrent = dim.id === currentDim.id
                return (
                  <Button
                    key={dim.id}
                    size="sm"
                    variant={isCurrent ? 'primary' : 'secondary'}
                    aria-pressed={isCurrent}
                    // Another dimension resets the block on render; the current one restarts it here.
                    onClick={() => (isCurrent ? run() : navigate(`/task/${dim.id}`))}
                  >
                    {dim.markerGlyph} {dim.code}
                  </Button>
                )
              })}
            </div>

            {showTable && (
              <div className="w-full mt-2">
                <EventsTable events={tableEvents} />
              </div>
            )}
          </div>
        </aside>
      )}
    </div>
  )
}
