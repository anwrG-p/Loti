import { newId } from '../../utils/newId'

/* "Delete my data" in one tab, seen by the others. Each purge leaves a new random mark in localStorage
   (nothing about the user). A tab that started under another mark is stale: it still holds the deleted
   data in memory, so it may send nothing and write nothing shared (every writer of personal data checks
   isStale or uses writeShared), and it reloads, which drops all of it and reads the storage as it is now. */
export const PURGE_KEY = 'synapsetwin_purge_v1'

let mine = ''
const stored = () => {
  try {
    return localStorage.getItem(PURGE_KEY) ?? ''
  } catch {
    return mine // unreadable says nothing about a purge
  }
}

/** sessionStorage outlives a discarded tab and is copied to a duplicated one: drop what an older mark left. */
function dropOldSession() {
  try {
    if ((sessionStorage.getItem(PURGE_KEY) ?? '') === mine) return
    sessionStorage.clear()
    sessionStorage.setItem(PURGE_KEY, mine)
  } catch {
    // blocked: nothing was stored
  }
}
mine = stored()
dropOldSession()

export const isStale = () => stored() !== mine

/** localStorage.setItem for personal data. Throws as setItem does. */
export function writeShared(key: string, value: string): void {
  if (!isStale()) localStorage.setItem(key, value)
}

/** Called before the purge clears storage (running tabs stop writing) and again after (a tab that
    started in between read data about to go). With adopt false this tab becomes stale as well. */
export function markPurged(adopt = true): void {
  try {
    localStorage.setItem(PURGE_KEY, newId())
  } catch {
    // Full. Removing the old mark is a change too; the second call comes after the clearing made room.
    try {
      localStorage.removeItem(PURGE_KEY)
    } catch {
      // blocked: no other tab shares anything with this one
    }
  }
  if (!adopt) return
  mine = stored()
  dropOldSession()
}

const reload = () => window.location.reload()

/** Run on a storage event and whenever the tab wakes: a frozen tab misses the event. */
export function followPurge(e?: Event, restart = reload): void {
  const wiped = e instanceof StorageEvent && e.key === null // all of storage was cleared, a '' mark included
  if (!wiped && !isStale()) return
  try {
    sessionStorage.clear()
  } catch {
    // blocked: nothing was stored
  }
  restart()
}
