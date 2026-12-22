import { useMemo, useState, useSyncExternalStore } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import type { BaselineResult } from './BaselinePage'
import { Momo } from '../components/features/characters'
import { Button } from '../components/ui/Button'
import { tracker } from '../features/assessment/telemetry/tracker'
import { LoginSheet } from '../features/flow/LoginSheet'
import { PillarRadar } from '../features/insights/PillarRadar'
import { pillarScores } from '../features/insights/pillars'
import { useSessionStore } from '../features/insights/sessionStore'

const subscribe = (fn: () => void) => tracker.subscribe(fn)
const consentNow = () => tracker.getStatus().consent

const WORDS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten']

// Honest about a run where some exercise could not be shown. Without the baseline's count (a later
// visit), it claims nothing.
function finishedLine(run: BaselineResult | null): string {
  if (!run || typeof run.finished !== 'number') return 'Good job!'
  if (run.finished === run.total) return `Good job! You finished all ${WORDS[run.total] ?? run.total}.`
  if (run.finished === 0) return `You finished 0 of ${run.total}.`
  return `Good job! You finished ${run.finished} of ${run.total}.`
}

/* Results, in order: the radar blurred ("Your results are ready") and Momo's "Good job!";
   one button opens the sheet (Loti with Google per R4 or guest, then the equal consent choice, R3;
   with no Google client id it opens on the consent choice); the choice un-blurs the radar; one button goes to the dashboard. Someone who already chose
   sees the clear radar at once. Each step: one message, one action (rules 13, 14). */
export default function ResultsPage() {
  const navigate = useNavigate()
  const run = useLocation().state as BaselineResult | null
  const latest = useSessionStore((s) => s.sessions.at(-1))
  const consent = useSyncExternalStore(subscribe, consentNow)
  const [sheet, setSheet] = useState(false)
  const [chose, setChose] = useState(false) // chose on this visit: focus moves to the next step
  const scores = useMemo(() => (latest ? pillarScores(latest.inputs) : null), [latest])

  if (!scores) return <Navigate to="/" replace />
  const blurred = sheet || consent === 'pending'

  return (
    <div className="mx-auto flex max-w-xl flex-col items-center gap-5 pt-2 pb-6 text-center sm:gap-6 sm:pt-4 sm:pb-12">
      <h1 className="font-display text-3xl font-bold text-ink">{blurred ? 'Your results are ready' : 'Your results'}</h1>
      <PillarRadar scores={scores} blurred={blurred} className="max-w-lg" />
      {blurred ? (
        <>
          <div className="flex items-center gap-3">
            <Momo celebrate size="md" />
            <p className="text-lg text-ink">{finishedLine(run)}</p>
          </div>
          <Button size="lg" onClick={() => setSheet(true)}>
            See my results
          </Button>
          {sheet && (
            <LoginSheet
              askConsent
              onClose={() => setSheet(false)}
              onFinish={() => {
                setSheet(false)
                setChose(true)
              }}
            />
          )}
        </>
      ) : (
        <Button size="lg" autoFocus={chose} onClick={() => navigate('/dashboard')}>
          Go to my space
        </Button>
      )}
    </div>
  )
}
