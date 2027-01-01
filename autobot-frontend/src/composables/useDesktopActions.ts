// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** The chat Desktop's toolbar actions (#74): screenshot, typing, Ctrl+Alt+Del and clipboard. */

import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { isHttpError } from '@autobot/ui'
import { useVncControls, type VncActionResponse } from '@autobot/vnc'
import { getApiBase } from '@/config/ssot-config'
import { controlErrorText, DESKTOP_MOVED_CODE, movedThisViewer } from '@/components/desktop/controlErrors'
import ApiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useDesktopActions')

export interface DesktopActionsOptions {
  /** The selected host id (#22145), read on every call. */
  hostId: () => string
  /** The chat and viewer node a request names, and a path with them appended (useDesktopScope). */
  scope: () => Record<string, string>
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
    request: async <T,>(method: 'GET' | 'POST', path: string, body?: unknown): Promise<T> => {
      const sentAs = options.scope().node_id
      const url = options.scoped(path)
      try {
        return await (method === 'GET' ? ApiClient.get<T>(url) : ApiClient.post<T>(url, body))
      } catch (err) {
        // #22311: only a refusal for the node still on screen takes the viewer down.
        if (isHttpError(err) && movedThisViewer(err.code, sentAs, options.scope().node_id)) options.onMoved()
        throw err
      }
    },
  })

  function fail(what: string, result: VncActionResponse): void {
    logger.error(`${what} failed:`, result.message)
    // A moved desktop was dealt with where the request was made, which knows the node it named.
    if (result.code !== DESKTOP_MOVED_CODE) options.onError(controlErrorText(result, t))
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
