// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Ctrl/Cmd+Shift+Space presses the microphone button of the page on screen (#20100), so that it does exactly what a
 * click does, the messages included. A microphone button offers itself by naming the keys in `aria-keyshortcuts`.
 */
export const VOICE_SHORTCUT_ARIA = 'Control+Shift+Space Meta+Shift+Space'

const OFFERED = `button[aria-keyshortcuts="${VOICE_SHORTCUT_ARIA}"]`

/** A running dictation comes first, so that the keys stop it; then the voice conversation's button, which is in
 *  front of the composer's when both are on screen. */
function offeredControl(): HTMLButtonElement | null {
  return (
    document.querySelector<HTMLButtonElement>(`${OFFERED}[aria-pressed="true"]`) ??
    document.querySelector<HTMLButtonElement>(`${OFFERED}[data-voice-conversation]`) ??
    document.querySelector<HTMLButtonElement>(OFFERED)
  )
}

/** That button, unless an open dialog (`aria-modal`, as the kit's modal and drawer say it) is in front of it: a
 *  click could not reach it either. */
export function voiceControl(): HTMLButtonElement | null {
  const button = offeredControl()
  const dialogs = Array.from(document.querySelectorAll('[aria-modal="true"]'))
  return button && dialogs.every((dialog) => dialog.contains(button)) ? button : null
}

/** A disabled button ignores this, as it ignores a click. */
export function pressVoiceControl(): void {
  voiceControl()?.click()
}

function forgetRelease(): void {
  window.removeEventListener('keyup', swallowRelease, true)
  window.removeEventListener('keydown', forgetOnNewPress, true)
  window.removeEventListener('blur', forgetRelease)
}

function swallowRelease(event: KeyboardEvent): void {
  if (event.key !== ' ') return
  event.preventDefault()
  forgetRelease()
}

/** macOS reports no release while Cmd is held, so the next press of Space ends the wait too. */
function forgetOnNewPress(event: KeyboardEvent): void {
  if (event.key === ' ' && !event.repeat) forgetRelease()
}

/** Some browsers click a focused button when Space is released, which would undo what the keys just did. */
export function swallowSpaceRelease(): void {
  window.addEventListener('keyup', swallowRelease, true)
  window.addEventListener('keydown', forgetOnNewPress, true)
  window.addEventListener('blur', forgetRelease)
}
