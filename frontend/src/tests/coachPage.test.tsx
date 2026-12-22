import { markPurged } from '../features/privacy/crossTabPurge'
import { act, cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import CoachPage from '../pages/CoachPage'
import { useGoalsStore } from '../features/insights/goals'
import { useSessionStore } from '../features/insights/sessionStore'
import { LotiBubbles } from '../features/loti/LotiBubbles'
import { LOTI_SESSION_KEY, MAX_TURNS, loadLotiSession, useLotiSession } from '../features/loti/lotiSession'
import { createCoachBrain, keywordCrisisGate } from '../features/loti/coachAdapter'
import { tracker } from '../features/assessment/telemetry/tracker'
import { deleteMyData } from '../features/privacy/myData'
import type { LotiMessage } from '../features/loti/types'

function Where() {
  const loc = useLocation()
  return <p data-testid="where">{loc.pathname + loc.search}</p>
}

function renderAt(path = '/coach', page = <CoachPage />) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/coach" element={page} />
        <Route path="/dashboard" element={<LotiBubbles context={{ now: new Date(), hasGoalsThisYear: true, sessionsThisWeek: 0 }} />} />
        <Route path="*" element={<Where />} />
      </Routes>
    </MemoryRouter>,
  )
}

const log = () => screen.getByRole('log')
/** Words a sighted user sees: screen-reader-only and hidden text left out. */
function visibleWords(root: HTMLElement): number {
  const copy = root.cloneNode(true) as HTMLElement
  copy.querySelectorAll('.sr-only, [aria-hidden="true"], svg, title').forEach((n) => n.remove())
  return (copy.textContent ?? '').split(/\s+/).filter(Boolean).length
}

beforeEach(() => {
  // A Wednesday afternoon with nothing measured: Loti opens with "How was your day?".
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-10-28T15:00:00'))
})

afterEach(() => {
  cleanup() // unmount before the stores reset, so the reset does not re-render the page
  vi.useRealTimers()
  tracker.resetConsent()
  useLotiSession.getState().clear()
  useSessionStore.getState().clearSessions()
  useGoalsStore.getState().clearGoals()
  sessionStorage.clear()
  localStorage.clear()
  markPurged() // the purge mark went with it: start the next test under a new one
})

describe('CoachPage (/coach)', () => {
  it('shows Loti, one heading and the opening question with its chips, in a polite log', () => {
    renderAt()
    expect(screen.getByRole('heading', { level: 1 })).toBeInTheDocument()
    expect(screen.getAllByRole('img', { name: /loti/i }).length).toBeGreaterThanOrEqual(1)
    expect(log()).toHaveAttribute('aria-live', 'polite')
    expect(within(log()).getByText('How was your day?')).toBeInTheDocument()
    const chips = within(screen.getByRole('group', { name: /reply to loti/i })).getAllByRole('button')
    expect(chips.map((c) => c.textContent)).toEqual(['Great', 'Okay', 'Tough'])
    for (const chip of chips) expect(chip).toHaveAccessibleDescription('How was your day?')
  })

  it('keeps the visible words to 60 or fewer on first load, with no technical text', () => {
    const { container } = renderAt()
    expect(visibleWords(container)).toBeLessThanOrEqual(60)
    expect(container.textContent).not.toMatch(/gemini|model|LLM|v1\/|JSON|QUEST|SAT-JEPA|contract/i)
  })

  it('choosing a chip appends the reply on the right and Loti’s next bubble, and focus moves to the new chip', async () => {
    const user = userEvent.setup()
    renderAt()
    await user.click(screen.getByRole('button', { name: 'Great' }))
    const reply = within(log()).getByText('Great')
    expect(reply.closest('[data-from="you"]')).not.toBeNull()
    expect(within(log()).getByText('How was your day?')).toBeInTheDocument()
    expect(within(log()).getByText(/good to hear/i)).toBeInTheDocument()
    const next = screen.getByRole('button', { name: /yes, let's train/i })
    expect(next).toHaveFocus()
    expect(next).toHaveAccessibleDescription(/good to hear/i)
  })

  it('persists the history in the session and resumes it when the page comes back', async () => {
    const user = userEvent.setup()
    const first = renderAt()
    await user.click(screen.getByRole('button', { name: 'Great' }))
    expect(JSON.parse(sessionStorage.getItem(LOTI_SESSION_KEY) ?? 'null').turns).toHaveLength(2)
    first.unmount()

    renderAt()
    expect(within(log()).getByText('How was your day?')).toBeInTheDocument()
    expect(within(log()).getByText('Great')).toBeInTheDocument()
    expect(within(log()).getAllByText(/good to hear/i)).toHaveLength(1)
    expect(screen.getByRole('button', { name: /yes, let's train/i })).toBeInTheDocument()
  })

  it('continues a talk started on another page’s Loti bubble', async () => {
    const user = userEvent.setup()
    const dash = renderAt('/dashboard')
    await user.click(screen.getByRole('button', { name: 'Great' }))
    dash.unmount()

    renderAt()
    expect(within(log()).getByText('How was your day?')).toBeInTheDocument()
    expect(within(log()).getByText('Great')).toBeInTheDocument()
    expect(within(log()).getByText(/good to hear/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /yes, let's train/i })).toBeInTheDocument()
  })

  it('after a talk that ended elsewhere, keeps it and opens a new question below', async () => {
    const user = userEvent.setup()
    const dash = renderAt('/dashboard')
    await user.click(screen.getByRole('button', { name: 'Tough' }))
    dash.unmount()

    renderAt()
    expect(within(log()).getByText('Tough')).toBeInTheDocument()
    expect(within(log()).getByText(/sorry it was tough/i)).toBeInTheDocument()
    expect(within(log()).getAllByText('How was your day?')).toHaveLength(2)
    expect(screen.getByRole('button', { name: 'Great' })).toBeInTheDocument()
  })

  it('a talk that ends in place keeps the history and moves focus to the conversation', async () => {
    const user = userEvent.setup()
    renderAt()
    await user.click(screen.getByRole('button', { name: 'Tough' }))
    expect(within(log()).getByText(/sorry it was tough/i)).toBeInTheDocument()
    expect(screen.queryByRole('group', { name: /reply to loti/i })).toBeNull()
    expect(log()).toHaveFocus()
  })

  it('a train chip records the reply and leaves for the exercise', async () => {
    const user = userEvent.setup()
    renderAt()
    await user.click(screen.getByRole('button', { name: 'Great' }))
    await user.click(screen.getByRole('button', { name: /yes, let's train/i }))
    expect(screen.getByTestId('where').textContent).not.toBe('/coach')
    expect(useLotiSession.getState().turns.at(-1)).toMatchObject({ from: 'you', text: "Yes, let's train" })
  })

  it('"Start over" is hidden on a fresh talk, then clears the history and asks again', async () => {
    const user = userEvent.setup()
    renderAt()
    expect(screen.queryByRole('button', { name: /start over/i })).toBeNull()
    await user.click(screen.getByRole('button', { name: 'Great' }))
    await user.click(screen.getByRole('button', { name: /start over/i }))
    expect(within(log()).queryByText(/good to hear/i)).toBeNull()
    expect(within(log()).queryByText('Great')).toBeNull()
    expect(within(log()).getByText('How was your day?')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Great' })).toHaveFocus()
    expect(useLotiSession.getState().turns).toEqual([])
  })

  it('Escape does nothing destructive', async () => {
    const user = userEvent.setup()
    renderAt()
    await user.click(screen.getByRole('button', { name: 'Great' }))
    await user.keyboard('{Escape}')
    expect(within(log()).getByText('Great')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /yes, let's train/i })).toBeInTheDocument()
  })

  it('works from the keyboard: Tab to a chip, Enter picks it', async () => {
    const user = userEvent.setup()
    renderAt()
    screen.getByRole('button', { name: 'Okay' }).focus()
    await user.keyboard('{Enter}')
    expect(within(log()).getByText(/thanks for telling me/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /yes, let's try one/i })).toHaveFocus()
  })

  it('a pick keeps the answered question in place: the log gains only the reply and the new bubble', async () => {
    const user = userEvent.setup()
    renderAt()
    const bubble = () => within(log()).getAllByText('How was your day?')[0]!.closest('[data-from="loti"]')
    const question = bubble()
    const removed: Node[] = []
    const added: Node[] = []
    const observer = new MutationObserver((records) => {
      for (const r of records) {
        removed.push(...r.removedNodes)
        added.push(...r.addedNodes)
      }
    })
    observer.observe(log(), { childList: true })
    await user.click(screen.getByRole('button', { name: 'Great' }))
    for (const r of observer.takeRecords()) {
      removed.push(...r.removedNodes)
      added.push(...r.addedNodes)
    }
    observer.disconnect()
    expect(bubble()).toBe(question)
    expect(removed).toHaveLength(0)
    expect(added.map((n) => n.textContent)).toEqual(['You: Great', expect.stringMatching(/^Loti: Good to hear/)])
  })

  it('only Loti’s bubble animates in; the chips never start hidden', () => {
    renderAt()
    expect(screen.getByRole('group', { name: /reply to loti/i }).className).not.toMatch(/anim-/)
  })

  it('never runs an action from a tampered session: it only ends the talk', async () => {
    const user = userEvent.setup()
    sessionStorage.setItem(
      LOTI_SESSION_KEY,
      JSON.stringify({
        version: 1,
        turns: [],
        current: { id: 'day-great', text: 'Want to go?', choices: [{ id: 'go', label: 'Go', action: { kind: 'navigate', to: 'https://example.com' } }] },
      }),
    )
    useLotiSession.setState(loadLotiSession())
    renderAt()
    await user.click(screen.getByRole('button', { name: 'Go' }))
    expect(screen.queryByTestId('where')).toBeNull()
    expect(screen.getByRole('heading', { level: 1 })).toBeInTheDocument()
  })

  it('shows no disclosure while the LLM path is off (the default)', () => {
    renderAt()
    expect(screen.queryByText(/not a doctor/i)).toBeNull()
  })

  it('shows one muted disclosure line when the LLM path is on, still within 60 words', () => {
    const { container } = renderAt('/coach', <CoachPage brain={createCoachBrain({ enabled: true, crisisGate: keywordCrisisGate })} />)
    expect(screen.getByText('Loti is an AI guide, not a doctor.')).toBeInTheDocument()
    expect(visibleWords(container)).toBeLessThanOrEqual(60)
  })

  it('keys history by turn id, so trimming at the cap keeps every node and its text', async () => {
    const user = userEvent.setup()
    const day = { id: 'day', text: 'How was your day?', choices: [{ id: 'great', label: 'Great', action: { kind: 'reply' as const, nodeId: 'day-great' } }] }
    const turns = Array.from({ length: MAX_TURNS }, (_, n) => ({ n, from: n % 2 ? ('you' as const) : ('loti' as const), text: `turn ${n}` }))
    useLotiSession.setState({ turns, current: day })
    renderAt()
    const last = within(log()).getByText(`turn ${MAX_TURNS - 1}`).closest('[data-from]')!
    await user.click(screen.getByRole('button', { name: 'Great' }))
    expect(useLotiSession.getState().turns).toHaveLength(MAX_TURNS)
    expect(within(log()).queryByText('turn 0')).toBeNull()
    expect(last.isConnected).toBe(true)
    expect(last.textContent).toBe(`You: turn ${MAX_TURNS - 1}`)
  })

  it('sending a message without consent does not grant consent and makes no network call', async () => {
    const user = userEvent.setup()
    const transport = vi.fn(async () => null)
    const brain = createCoachBrain({
      enabled: true,
      crisisGate: keywordCrisisGate,
      transport,
      consented: () => tracker.getStatus().coachConsent === 'granted',
    })
    renderAt('/coach', <CoachPage brain={brain} />)
    await user.type(screen.getByRole('textbox', { name: /message to loti/i }), 'How can I stay focused?')
    await user.click(screen.getByRole('button', { name: /send/i }))

    expect(transport).not.toHaveBeenCalled()
    expect(tracker.getStatus().coachConsent).not.toBe('granted')
    expect(screen.getByTestId('coach-consent-banner')).toBeInTheDocument()
  })

  it('offers the microphone only while AI replies are allowed', () => {
    renderAt()
    const mic = () => screen.queryByRole('button', { name: 'Speak to Loti' })
    expect(mic()).toBeNull()
    act(() => tracker.setCoachConsent(true))
    expect(mic()).toBeInTheDocument()
    act(() => tracker.setCoachConsent(false))
    expect(mic()).toBeNull()
  })

  it('does not prompt again after a coach refusal', () => {
    tracker.setCoachConsent(false)
    renderAt('/coach', <CoachPage brain={createCoachBrain({ enabled: true, crisisGate: keywordCrisisGate })} />)
    expect(screen.queryByTestId('coach-consent-banner')).toBeNull()
  })

  it('keeps legacy, pre-consent and crisis exchanges visible but out of later transcripts, even after reload', async () => {
    const user = userEvent.setup()
    sessionStorage.setItem(LOTI_SESSION_KEY, JSON.stringify({
      version: 1, turns: [{ from: 'you', text: 'legacy text' }, { from: 'loti', text: 'legacy reply' }],
      current: { id: 'old', text: 'legacy question', choices: [] },
    }))
    useLotiSession.setState(loadLotiSession())
    const transport = vi.fn(() => ({ id: 'coach', text: 'shared answer', choices: [] }))
    const brain = createCoachBrain({
      enabled: true, crisisGate: keywordCrisisGate, transport,
      consented: () => tracker.getStatus().coachConsent === 'granted',
    })
    const page = renderAt('/coach', <CoachPage brain={brain} />)
    const send = async (text: string) => {
      await user.type(screen.getByRole('textbox'), text)
      await user.click(screen.getByRole('button', { name: 'Send' }))
    }
    await send('private question')
    expect(screen.getByRole('link', { name: 'Choose in Privacy' })).toHaveAttribute('href', '/privacy')
    await act(async () => { await tracker.choose({ coach: true, telemetry: false }, '18_plus') })
    await send('I want to hurt myself')
    await send('shared question')
    expect(transport).toHaveBeenCalledTimes(1)
    page.unmount()
    useLotiSession.setState(loadLotiSession())
    renderAt('/coach', <CoachPage brain={brain} />)
    await send('next question')
    for (const text of ['legacy text', 'legacy reply', 'legacy question', 'private question', 'reflecting on your practice', 'I want to hurt myself', 'emergency number']) {
      expect(log()).toHaveTextContent(text)
    }
    expect(transport).toHaveBeenNthCalledWith(1, 'shared question', expect.anything(), [])
    expect(transport).toHaveBeenNthCalledWith(2, 'next question', expect.anything(), [
      { from: 'you', text: 'shared question' }, { from: 'loti', text: 'shared answer' },
    ])
  })

  it.each(['resolve', 'reject'])('a late coach request cannot restore a purged talk on %s', async (outcome) => {
    const user = userEvent.setup()
    let finish!: () => void
    const pending = new Promise<LotiMessage>((resolve, reject) => {
      finish = () => outcome === 'resolve' ? resolve({ id: 'late', text: 'late reply', choices: [] }) : reject(new Error('offline'))
    })
    tracker.setCoachConsent(true)
    const brain = createCoachBrain({ enabled: true, crisisGate: keywordCrisisGate, consented: () => true, transport: () => pending })
    const page = renderAt('/coach', <CoachPage brain={brain} />)
    await user.type(screen.getByRole('textbox'), 'pending question')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    page.unmount()
    expect(await deleteMyData()).toBe(true)
    finish()
    await pending.catch(() => null)
    expect(useLotiSession.getState().turns).toEqual([])
    expect(sessionStorage.getItem(LOTI_SESSION_KEY)).toBeNull()
  })

  it('typing a message into chat input appends user turn and renders Loti reply', async () => {
    const user = userEvent.setup()
    const mockBrain = {
      ...createCoachBrain({ enabled: true, crisisGate: keywordCrisisGate }),
      ask: vi.fn(async () => ({
        id: 'reply-1',
        text: 'Great focus strategy!',
        choices: [],
      })),
    }
    renderAt('/coach', <CoachPage brain={mockBrain} />)
    const input = screen.getByRole('textbox', { name: /message to loti/i })
    await user.type(input, 'How can I stay focused?')
    await user.click(screen.getByRole('button', { name: /send/i }))

    expect(mockBrain.ask).toHaveBeenCalledTimes(1)
    expect(mockBrain.ask).toHaveBeenCalledWith('How can I stay focused?', expect.anything(), [], expect.any(Function))
    expect(within(log()).getByText('How can I stay focused?')).toBeInTheDocument()
    expect(within(log()).getByText('Great focus strategy!')).toBeInTheDocument()
  })

  describe('voice coaching integration', () => {
    it('renders voice toggle and allows toggling spoken guidance', async () => {
      const user = userEvent.setup()
      const mockSpeak = vi.fn()
      const mockCancel = vi.fn()
      Object.defineProperty(window, 'speechSynthesis', {
        writable: true,
        configurable: true,
        value: {
          speak: mockSpeak,
          cancel: mockCancel,
          getVoices: () => [],
        },
      })
      ;(window as unknown as Record<string, unknown>).SpeechSynthesisUtterance = class {
        text: string
        constructor(t: string) {
          this.text = t
        }
      }

      renderAt()
      const voiceBtn = screen.getByRole('button', { name: /voice off/i })
      expect(voiceBtn).toBeInTheDocument()

      await user.click(voiceBtn)
      expect(screen.getByRole('button', { name: /voice on/i })).toBeInTheDocument()
      expect(screen.getByRole('group', { name: /speech pace/i })).toBeInTheDocument()
    })

    it('renders speech recognition mic button when supported', () => {
      tracker.setCoachConsent(true)
      ;(window as unknown as Record<string, unknown>).SpeechRecognition = class {
        start = vi.fn()
        stop = vi.fn()
      }
      renderAt()
      expect(screen.getByRole('button', { name: /speak to loti/i })).toBeInTheDocument()
    })

    it('provides replay audio buttons on Loti messages', async () => {
      const user = userEvent.setup()
      const mockSpeak = vi.fn()
      Object.defineProperty(window, 'speechSynthesis', {
        writable: true,
        configurable: true,
        value: {
          speak: mockSpeak,
          cancel: vi.fn(),
          getVoices: () => [],
        },
      })
      ;(window as unknown as Record<string, unknown>).SpeechSynthesisUtterance = class {
        text: string
        constructor(t: string) {
          this.text = t
        }
      }

      renderAt()
      const playBtn = screen.getByRole('button', { name: /listen to this message/i })
      expect(playBtn).toBeInTheDocument()

      await user.click(playBtn)
      expect(mockSpeak).toHaveBeenCalled()
    })

    it('writes spoken text into chat input in real time when speech recognition emits results', async () => {
      const user = userEvent.setup()
      let recognitionInstance: any = null

      ;(window as unknown as Record<string, unknown>).SpeechRecognition = class {
        start = vi.fn()
        stop = vi.fn()
        onresult = null
        constructor() {
          recognitionInstance = this
        }
      }

      tracker.setCoachConsent(true)
      renderAt()
      const micBtn = screen.getByRole('button', { name: /speak to loti/i })
      await user.click(micBtn)

      expect(recognitionInstance).not.toBeNull()

      act(() => {
        recognitionInstance!.onresult?.({
          resultIndex: 0,
          results: [
            [{ transcript: 'I want to focus on mental rotation' }],
          ],
        })
      })

      const input = screen.getByRole('textbox', { name: /message to loti/i })
      expect((input as HTMLInputElement).value).toBe('I want to focus on mental rotation')
    })
  })
})
