// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { ref, onUnmounted } from 'vue'
import type { Ref } from 'vue'

/** The smallest step of the reported playback position, in seconds: fine enough to follow single words. */
const TIME_STEP_S = 0.1

/** A canvas cannot resolve `var(--…)`: it is given the token's value as the container has it now. */
function themeColors(element: HTMLElement): { waveColor?: string; progressColor?: string } {
  const style = getComputedStyle(element)
  const wave = style.getPropertyValue('--color-primary-light').trim()
  const progress = style.getPropertyValue('--color-primary').trim()
  return { ...(wave && { waveColor: wave }), ...(progress && { progressColor: progress }) }
}

/** `onError` hears a failure that `load` does not report: with precomputed peaks it may wait for ever. */
export function useWaveform(container: Ref<HTMLElement | null>, onError?: () => void) {
  const currentTime = ref(0)
  const duration = ref(0)
  const isPlaying = ref(false)
  let ws: import('wavesurfer.js').default | null = null
  // A theme or accent change is an attribute on the document element.
  const themeWatcher = new MutationObserver(() => {
    if (ws && container.value) ws.setOptions(themeColors(container.value))
  })
  themeWatcher.observe(document.documentElement, { attributeFilter: ['data-theme', 'data-accent', 'class'] })

  async function init(audioUrl: string, peaks?: number[]) {
    const WaveSurfer = (await import('wavesurfer.js')).default
    if (!container.value) return
    ws?.destroy()
    const created = WaveSurfer.create({
      container: container.value,
      ...themeColors(container.value),
      height: 64,
      normalize: true,
      fetchParams: { credentials: 'include' }, // the playback ticket is a cookie (#23668)
      // Precomputed peaks (#9466 /audio/waveform) skip client-side decoding.
      ...(peaks && peaks.length ? { peaks: [peaks] } : {}),
    })
    ws = created
    isPlaying.value = false
    ws.on('error', (err: Error) => {
      if (ws === created && err?.name !== 'AbortError') onError?.()
    })
    ws.on('timeupdate', (t: number) => {
      // It comes with every frame while playing; a seek while paused is always passed on.
      if (!isPlaying.value || Math.abs(t - currentTime.value) >= TIME_STEP_S) currentTime.value = t
    })
    ws.on('ready', () => { duration.value = ws!.getDuration() })
    ws.on('play', () => { isPlaying.value = true })
    ws.on('pause', () => { isPlaying.value = false })
    try {
      await ws.load(audioUrl)
    } catch (err) {
      // wavesurfer v8 rejects a load that a newer one supersedes, with AbortError, where v7
      // resolved it quietly. `init` is fired from `onMounted` and from a `watch` on the url,
      // and neither call site awaits the promise it returns -- so switching recording before
      // the first finishes loading surfaced as an unhandled rejection. Destroying the old
      // instance above is what supersedes it, so this is the ordinary path, not an edge case.
      if ((err as { name?: string } | null)?.name !== 'AbortError') throw err
    }
  }

  function seekTo(seconds: number) {
    if (ws && duration.value > 0) ws.seekTo(seconds / duration.value)
  }

  function togglePlay() { ws?.playPause() }

  onUnmounted(() => {
    themeWatcher.disconnect()
    ws?.destroy()
    ws = null
  })

  return { currentTime, duration, isPlaying, init, seekTo, togglePlay }
}
