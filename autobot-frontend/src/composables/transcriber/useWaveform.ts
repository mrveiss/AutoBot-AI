// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { ref, onUnmounted } from 'vue'
import type { Ref } from 'vue'

/** `onError` hears a failure that `load` does not report: with precomputed peaks it may wait for ever. */
export function useWaveform(container: Ref<HTMLElement | null>, onError?: () => void) {
  const currentTime = ref(0)
  const duration = ref(0)
  const isPlaying = ref(false)
  let ws: import('wavesurfer.js').default | null = null

  async function init(audioUrl: string, peaks?: number[]) {
    const WaveSurfer = (await import('wavesurfer.js')).default
    if (!container.value) return
    ws?.destroy()
    const created = WaveSurfer.create({
      container: container.value,
      waveColor: 'var(--color-primary-300, #93c5fd)',
      progressColor: 'var(--color-primary-600, #2563eb)',
      height: 64,
      normalize: true,
      fetchParams: { credentials: 'include' }, // the playback ticket is a cookie (#23668)
      // Precomputed peaks (#9466 /audio/waveform) skip client-side decoding.
      ...(peaks && peaks.length ? { peaks: [peaks] } : {}),
    })
    ws = created
    ws.on('error', (err: Error) => {
      if (ws === created && err?.name !== 'AbortError') onError?.()
    })
    ws.on('timeupdate', (t: number) => { currentTime.value = t })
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

  onUnmounted(() => { ws?.destroy(); ws = null })

  return { currentTime, duration, isPlaying, init, seekTo, togglePlay }
}
