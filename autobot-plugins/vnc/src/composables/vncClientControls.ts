// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The toolbar's controls for a desktop that is drawn in the page (#22144).
 *
 * noVNC's client, which already holds the connection, sends the keys and the clipboard, and the picture is read
 * from the canvas it draws on. Nothing is asked of a server.
 */
import { ref } from 'vue'
import type { VncClient } from '../types'
import type { VncActionResponse, VncToolbarControls } from './useVncControls'

/** X11 keysyms for the control characters a typed text may hold. */
const CONTROL_KEYSYMS: Record<string, number> = { '\n': 0xff0d, '\t': 0xff09 }

/** Latin-1 characters are their own keysym; every other character is its code point in the Unicode range. */
function keysymFor(character: string): number {
  const point = character.codePointAt(0)!
  return CONTROL_KEYSYMS[character] ?? (point <= 0xff ? point : 0x01000000 | point)
}

/** Runs one action on the client and answers as the server's routes do; *action* may add to the answer. */
async function act(action: (response: VncActionResponse) => void): Promise<VncActionResponse> {
  const response: VncActionResponse = { status: 'success', message: '' }
  try {
    action(response)
    return response
  } catch (error) {
    return { status: 'error', message: error instanceof Error ? error.message : String(error) }
  }
}

function pictureOf(screen: Element, noPictureText: string): string {
  const canvas = screen.querySelector('canvas')
  if (!canvas) throw new Error(noPictureText)
  return canvas.toDataURL('image/png').replace(/^data:image\/png;base64,/, '')
}

/** *noPictureText* is shown to the user, so the app passes it in its own language. */
export function vncClientControls(client: VncClient, screen: Element, noPictureText: string): VncToolbarControls {
  return {
    loading: ref(false),
    captureScreenshot: () => act((response) => { response.image_data = pictureOf(screen, noPictureText) }),
    keyboardType: (text) =>
      act(() => {
        for (const character of text.replace(/\r/g, '')) client.sendKey(keysymFor(character), null)
      }),
    sendCtrlAltDel: () => act(() => client.sendCtrlAltDel()),
    syncClipboard: (content) => act(() => client.clipboardPasteFrom(content)),
  }
}
