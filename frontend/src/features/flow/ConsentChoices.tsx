import { useState } from 'react'
import { Button } from '../../components/ui/Button'
import { Switch } from '../../components/ui/Switch'
import { tracker, type AgeBand, type ConsentPurpose } from '../assessment/telemetry/tracker'
import { COACH_ENABLED } from '../loti/coachAdapter'

/** The two purposes, in the order shown; the same words on the consent step and the privacy page.
    While the AI path is off (R14), purpose 2 says so: no claim of a reply that does not exist. */
export const PURPOSES: { id: ConsentPurpose; label: string }[] = [
  { id: 'telemetry', label: 'Save my answers to improve my training' },
  { id: 'coach', label: COACH_ENABLED ? 'Let Loti use AI to reply' : "Let Loti use AI to reply when it's available" },
]

const bands = [
  ['under_16', 'Under 16'],
  ['16_17', '16 to 17'],
  ['18_plus', '18 or over'],
] as const

type ConsentChoice = Record<ConsentPurpose, boolean>

export function ConsentChoices({
  initial = { telemetry: false, coach: false },
  submitLabel = 'Continue',
  onSubmit,
}: {
  initial?: ConsentChoice
  submitLabel?: string
  onSubmit: () => void
}) {
  const [age, setAge] = useState<AgeBand>()
  const [choice, setChoice] = useState<ConsentChoice>(initial)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const submit = async () => {
    if (!age || saving) return
    setSaving(true)
    const result = await tracker.choose(choice, age)
    setSaving(false)
    if (result === 'saved') return onSubmit()
    const { consent, coachConsent } = tracker.getStatus()
    setChoice({ telemetry: consent === 'granted', coach: coachConsent === 'granted' })
    if (result === 'locked') setAge('under_16')
    setError(result === 'locked' ? 'This device can’t change to an older age group.' : 'Couldn’t save your choices. Please try again.')
  }

  return (
    <div className="flex flex-col gap-4 text-ink">
      <fieldset disabled={saving} className="min-w-0">
        <legend className="font-medium">How old are you?</legend>
        <div className="flex flex-wrap gap-x-4">
          {bands.map(([band, label]) => (
            <label key={band} className="flex min-h-11 cursor-pointer items-center gap-2">
              <input
                type="radio"
                name="age"
                value={band}
                checked={age === band}
                onChange={() => { setAge(band); setError('') }}
                className="focus-ring size-5 accent-brand dark:scheme-dark"
              />
              {label}
            </label>
          ))}
        </div>
        {age === 'under_16' ? (
          <p>You can keep playing. Your answers and chats stay on this device.</p>
        ) : age && (
          <ul className="m-0 flex list-none flex-col gap-3 p-0">
            {PURPOSES.map((p) => (
              <li key={p.id}>
                <Switch
                  label={p.label}
                  checked={choice[p.id]}
                  onChange={(on) => setChoice((c) => ({ ...c, [p.id]: on }))}
                  className="rounded-2xl border border-border bg-surface px-4 py-3"
                />
              </li>
            ))}
          </ul>
        )}
      </fieldset>
      {error && <p role="alert">{error}</p>}
      <Button size="lg" disabled={!age || saving} onClick={submit}>
        {submitLabel}
      </Button>
    </div>
  )
}
