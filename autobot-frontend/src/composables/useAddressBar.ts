// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { ref } from 'vue'

/**
 * A browser address bar: a focused field belongs to the user, so a page response
 * never overwrites what is being typed (#22142). An edit the user walked away from
 * without submitting survives a reload only: Back, Forward and page interaction
 * show where the page went, and Escape gives the field back to the page.
 */
export function useAddressBar(initialUrl: string) {
  const url = ref(initialUrl)
  const currentUrl = ref<string | null>(null)
  let focused = false
  let dirty = false

  /** The field shows `address` and follows the page again (a submit, or a dropped edit). */
  function takeAddress(address: string): void {
    url.value = address
    dirty = false
  }

  /** Escape drops an unsubmitted edit, as in a desktop browser. */
  function onKeydown(event: KeyboardEvent): void {
    if (event.key === 'Escape') takeAddress(currentUrl.value ?? initialUrl)
  }

  const inputEvents = {
    input: () => { dirty = true },
    focus: () => { focused = true },
    blur: () => { focused = false },
    keydown: onKeydown
  }

  /** The page reports its URL; a reload keeps an unsubmitted edit, other responses replace it. */
  function showPageUrl(pageUrl: string, { reload = false }: { reload?: boolean } = {}): void {
    currentUrl.value = pageUrl
    if (focused) return
    if (!reload) dirty = false
    if (!dirty) url.value = pageUrl
  }

  return { url, currentUrl, inputEvents, takeAddress, showPageUrl }
}
