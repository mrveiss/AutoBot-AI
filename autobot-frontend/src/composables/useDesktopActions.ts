// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** The chat Desktop's toolbar actions (#74): screenshot, typing, Ctrl+Alt+Del and clipboard. */

import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useVncControls, type VncActionResponse } from '@autobot/vnc'
import { getApiBase } from '@/config/ssot-config'
import { controlErrorText, DESKTOP_MOVED_CODE } from '@/components/desktop/controlErrors'
import ApiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useDesktopActions')

export interface DesktopActionsOptions {
  /** The selected host id (#22145), read on every call. */
  hostId: () => string
  /** Adds the chat and viewer node to a request path (useDesktopScope). */
  scoped: (path: string) => string
  /** The viewer's node is no longer the desktop (#22311). */
  onMoved: () => void
  /** Shows a failed action's text. */
  onError: (message: string) => void
}

export function useDesktopActions(options: DesktopActionsOptions) {
  const { t } = useI18n()
  const showScreenshotModal = ref(false)
  const screenshotData = ref<string | null>(null)
  const textToType = ref('')
  const showTypeDialog = ref(false)

  // #12931: the shared composable from @autobot/vnc, with this app's ApiClient injected so auth headers,
  // base-URL resolution and error-envelope handling are preserved. Every control goes through `request`.
  const vncControls = useVncControls({
    baseUrl: getApiBase(),
    hostId: options.hostId,
    request: <T,>(method: 'GET' | 'POST', path: string, body?: unknown): Promise<T> =>
      method === 'GET' ? ApiClient.get<T>(options.scoped(path)) : ApiClient.post<T>(options.scoped(path), body),
  })

  function fail(what: string, result: VncActionResponse): void {
    logger.error(`${what} failed:`, result.message)
    if (result.code === DESKTOP_MOVED_CODE) options.onMoved()
    else options.onError(controlErrorText(result, t))
  }

  async function takeScreenshot() {
    const result = await vncControls.captureScreenshot()
    if (result.status === 'success' && result.image_data) {
      screenshotData.value = `data:image/png;base64,${result.image_data}`
      showScreenshotModal.value = true
    } else {
      fail('Screenshot', result)
    }
  }

  async function handleTypeText() {
    if (!textToType.value.trim()) return

    const result = await vncControls.keyboardType(textToType.value)
    if (result.status === 'success') {
      textToType.value = ''
      showTypeDialog.value = false
    } else {
      fail('Type text', result)
    }
  }

  async function sendCtrlAltDel() {
    const result = await vncControls.sendCtrlAltDel()
    if (result.status !== 'success') fail('Ctrl+Alt+Del', result)
  }

  async function pasteFromClipboard() {
    try {
      const text = await navigator.clipboard.readText()
      const result = await vncControls.syncClipboard(text)
      if (result.status !== 'success') fail('Clipboard sync', result)
    } catch (err) {
      logger.error('Clipboard read failed:', err)
      options.onError(t('desktop.interface.errorClipboardRead'))
    }
  }

  return {
    showScreenshotModal,
    screenshotData,
    textToType,
    showTypeDialog,
    takeScreenshot,
    handleTypeText,
    sendCtrlAltDel,
    pasteFromClipboard,
  }
}
