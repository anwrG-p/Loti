import { seedPair } from './seedPair'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AppShell } from '../components/layout/AppShell'
import { tracker } from '../features/assessment/telemetry/tracker'
import { GOALS_KEY, useGoalsStore } from '../features/insights/goals'
import { SESSIONS_KEY, useSessionStore } from '../features/insights/sessionStore'
import PrivacyPage from '../pages/PrivacyPage'
import { useAppStore } from '../state/useAppStore'

// The tracker singleton is only spied on, never filled, so no state leaks between tests.
// Unmount before resetting the store, or the reset re-renders a mounted AppShell outside act().
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  localStorage.removeItem('aura_uid')
  useAppStore.getState().setSimulateOffline(false)
})

// "Delete my data", then the dialog's Delete (the old two-step purge modal, rewritten by 09d).
const deleteMyData = () => {
  fireEvent.click(screen.getByRole('button', { name: 'Delete my data' }))
  fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
}

describe('UI telemetry goes through the Tracker', () => {
  // Ticket 09a: one plain line, no counts, no queue words, no sync promise.
  it('when the tracker is offline the shell says so in one plain line', () => {
    vi.spyOn(tracker, 'getStatus').mockReturnValue({
      isOnline: false,
      queuedCount: 3,
      droppedCount: 0,
      maxCapacity: 500,
      consent: 'granted',
      coachConsent: 'pending',
    })
    render(
      <MemoryRouter initialEntries={['/dashboard']}>
        <AppShell>
          <p>page</p>
        </AppShell>
      </MemoryRouter>,
    )
    expect(screen.getByRole('status')).toHaveTextContent("You're offline. Your answers are saved on this device.")
  })

  const renderShell = () =>
    render(
      <MemoryRouter initialEntries={['/dashboard']}>
        <AppShell>
          <p>page</p>
        </AppShell>
      </MemoryRouter>,
    )

  it('while consent is pending the offline banner promises no sync', () => {
    vi.spyOn(tracker, 'getStatus').mockReturnValue({
      isOnline: true,
      queuedCount: 2,
      droppedCount: 0,
      maxCapacity: 500,
      consent: 'pending',
      coachConsent: 'pending',
    })
    useAppStore.getState().setSimulateOffline(true)
    renderShell()
    const banner = screen.getByRole('status')
    expect(banner).not.toHaveTextContent(/sync/i)
    expect(banner).not.toHaveTextContent(/Ready/i) // nothing is ready to go out yet
    expect(banner).toHaveTextContent('saved on this device')
  })

  it('after a decline there is no offline banner: nothing is kept to send', () => {
    vi.spyOn(tracker, 'getStatus').mockReturnValue({
      isOnline: false,
      queuedCount: 0,
      droppedCount: 0,
      maxCapacity: 500,
      consent: 'denied',
      coachConsent: 'pending',
    })
    renderShell()
    expect(screen.queryByText(/offline/i)).not.toBeInTheDocument()
  })

  const renderPrivacy = () =>
    render(
      <MemoryRouter>
        <PrivacyPage />
      </MemoryRouter>,
    )
  const statusWith = (consent: 'pending' | 'granted' | 'denied') =>
    vi.spyOn(tracker, 'getStatus').mockReturnValue({
      isOnline: true,
      queuedCount: 0,
      droppedCount: 0,
      maxCapacity: 500,
      consent,
      coachConsent: 'pending',
    })

  it.each([
    ['pending', /Not chosen yet/i],
    ['granted', /Your answers are saved/i],
    ['denied', /kept on this device only/i],
  ] as const)('the privacy page states the %s consent in one plain line', (consent, line) => {
    statusWith(consent)
    renderPrivacy()
    expect(screen.getByTestId('consent-line')).toHaveTextContent(line)
    // Only the quiet link is visible; the two equal switches sit behind it.
    expect(screen.queryByRole('switch')).not.toBeInTheDocument()
  })

  it('before any choice the link reads "Choose"', () => {
    statusWith('pending')
    renderPrivacy()
    expect(screen.getByRole('button', { name: /^Choose$/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Change$/ })).not.toBeInTheDocument()
  })

  it('"Change" reveals the two equal switches, set to what holds now, and Done records both', async () => {
    statusWith('granted')
    const choose = vi.spyOn(tracker, 'choose').mockResolvedValue('saved')
    renderPrivacy()
    const toggle = screen.getByRole('button', { name: /^Change$/ })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(screen.getByLabelText('16 to 17'))
    const save = screen.getByRole('switch', { name: 'Save my answers to improve my training' })
    const ai = screen.getByRole('switch', { name: "Let Loti use AI to reply when it's available" })
    expect(save).toHaveAttribute('aria-checked', 'true')
    expect(ai).toHaveAttribute('aria-checked', 'false')
    expect(save.className).toBe(ai.className) // equal weight (R3)
    fireEvent.click(save)
    fireEvent.click(ai)
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(choose).toHaveBeenCalledExactlyOnceWith({ telemetry: false, coach: true }, '16_17')
    await waitFor(() => expect(screen.queryByRole('switch')).not.toBeInTheDocument())
  })

  it('the privacy purge resets consent, so nothing is sent until the user accepts again', () => {
    vi.spyOn(tracker, 'clear').mockReturnValue(0)
    const reset = vi.spyOn(tracker, 'resetConsent').mockImplementation(() => {})
    renderPrivacy()
    deleteMyData()
    expect(reset).toHaveBeenCalledOnce()
  })

  it('confirming the privacy purge clears the tracker queue and says so', async () => {
    const clear = vi.spyOn(tracker, 'clear').mockReturnValue(3)
    render(
      <MemoryRouter>
        <PrivacyPage />
      </MemoryRouter>,
    )
    deleteMyData()
    expect(clear).toHaveBeenCalledOnce()
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Deleted from this device.'))
  })

  it('a demo purge keeps the id for later server deletion and explains the local-only result', async () => {
    vi.stubEnv('VITE_USE_MOCKS', 'true')
    vi.stubGlobal('fetch', vi.fn())
    localStorage.setItem('aura_uid', 'possibly-synced')
    renderPrivacy()
    deleteMyData()
    expect(fetch).not.toHaveBeenCalled()
    expect(localStorage.getItem('aura_uid')).toBe('possibly-synced')
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/server data.*unchanged/i))
  })

  it('the privacy purge forgets the anonymous id, so later telemetry is not linked to it', async () => {
    vi.stubEnv('VITE_USE_MOCKS', 'false')
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ deleted_events: 0, deleted_chat_turns: 0, deleted_files: 0 })))
    vi.spyOn(tracker, 'clear').mockReturnValue(0)
    seedPair('old-anonymous-id')
    render(
      <MemoryRouter>
        <PrivacyPage />
      </MemoryRouter>,
    )
    deleteMyData()
    await waitFor(() => expect(localStorage.getItem('aura_uid')).toBeNull())
  })

  it('the privacy purge clears the local sessions and goals', () => {
    vi.spyOn(tracker, 'clear').mockReturnValue(0)
    useSessionStore.getState().addSession({ id: 's1', at: '2026-10-31T10:00:00Z', inputs: { MST_LDI: { score: 60, trials: 20 } } })
    useGoalsStore.getState().setGoal('memory', 10)
    render(
      <MemoryRouter>
        <PrivacyPage />
      </MemoryRouter>,
    )
    deleteMyData()
    expect(useSessionStore.getState().sessions).toEqual([])
    expect(useGoalsStore.getState().goals).toEqual({})
    expect(localStorage.getItem(SESSIONS_KEY)).toBeNull()
    expect(localStorage.getItem(GOALS_KEY)).toBeNull()
  })
})
