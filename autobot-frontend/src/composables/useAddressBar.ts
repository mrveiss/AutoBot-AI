// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { ref } from 'vue'

/**
 * A browser address bar: a focused field belongs to the user, so a page response
 * never overwrites what is being typed (#22142). An edit the user walked away from
 * without submitting survives a reload only: Back, Forward and page interaction
 * show where the page went, and Escape gives the field back to the page. A response
 * to a request older than the latest edit or submit leaves the field alone.
 */
export function useAddressBar(initialUrl: string) {
  const url = ref(initialUrl)
  const currentUrl = ref<string | null>(null)
  let focused = false
  let dirty = false
  let clock = 0
  let textAt = 0 // when the user last typed or submitted; 0 once Escape drops the text

  /** The field shows `address` and follows the page again. */
  function followFrom(address: string): void {
    url.value = address
    dirty = false
  }

  /** A submit: the field shows `address`, which a request already in flight must not replace. */
  function takeAddress(address: string): void {
    textAt = ++clock
    followFrom(address)
  }

  /** Call when a page request starts; its response passes the result to `showPageUrl`. */
  function startRequest(): number {
    return clock
  }

  /** Escape drops an unsubmitted edit, as in a desktop browser. */
  function onKeydown(event: KeyboardEvent): void {
    if (event.key !== 'Escape') return
    textAt = 0
    followFrom(currentUrl.value ?? initialUrl)
  }

  const inputEvents = {
    input: () => {
      dirty = true
      textAt = ++clock
    },
    focus: () => { focused = true },
    blur: () => { focused = false },
    keydown: onKeydown
  }

  /** The page reports its URL; a reload keeps an unsubmitted edit, other responses replace it. */
  function showPageUrl(pageUrl: string, since: number, { reload = false }: { reload?: boolean } = {}): void {
    currentUrl.value = pageUrl
    if (focused || textAt > since) return
    if (!reload) dirty = false
    if (!dirty) url.value = pageUrl
  }

  return { url, currentUrl, inputEvents, takeAddress, startRequest, showPageUrl }
}
