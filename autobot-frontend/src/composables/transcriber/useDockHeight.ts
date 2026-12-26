// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The height of a sticky dock, so that what is scrolled to can stop below it. A video is taller than a waveform. */
import { onUnmounted, ref, watch, type Ref } from 'vue'

export function useDockHeight(dock: Ref<HTMLElement | null>): Ref<number> {
  const height = ref(0)
  let observer: ResizeObserver | null = null
  watch(dock, (element) => {
    observer?.disconnect()
    observer = null
    height.value = element?.offsetHeight ?? 0
    if (!element || typeof ResizeObserver === 'undefined') return
    observer = new ResizeObserver(() => {
      height.value = element.offsetHeight
    })
    observer.observe(element)
  })
  onUnmounted(() => observer?.disconnect())
  return height
}
