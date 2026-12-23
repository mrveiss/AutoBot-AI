// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { ref } from 'vue'

/**
 * A browser address bar: a focused or edited field belongs to the user, so a
 * page response does not overwrite what is being typed (#22142).
 */
export function useAddressBar(initialUrl: string) {
  const url = ref(initialUrl)
  const currentUrl = ref<string | null>(null)
  let focused = false
  let dirty = false

  const inputEvents = {
    input: () => { dirty = true },
    focus: () => { focused = true },
    blur: () => { focused = false }
  }

  /** The user submitted the address: the field follows the page again. */
  function takeAddress(address: string): void {
    url.value = address
    dirty = false
  }

  function showPageUrl(pageUrl: string): void {
    currentUrl.value = pageUrl
    if (!focused && !dirty) url.value = pageUrl
  }

  return { url, currentUrl, inputEvents, takeAddress, showPageUrl }
}
