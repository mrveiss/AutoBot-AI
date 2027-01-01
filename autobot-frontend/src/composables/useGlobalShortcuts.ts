// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { type Ref } from 'vue'
import { useRouter } from 'vue-router'
import { useChatStore } from '@/stores/useChatStore'
import { useCommandPaletteHotkey, useKeyboardShortcut } from '@/composables/useKeyboard'
import { pressVoiceControl, swallowSpaceRelease, voiceControl } from '@/composables/voiceShortcut'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useGlobalShortcuts')

export interface GlobalShortcutsOptions {
  /** Ref to the CommandPalette component instance with an `open()` method */
  commandPaletteRef: Ref<{ open: () => void } | null>
}

/**
 * Registers app-wide keyboard shortcuts for power-user navigation.
 *
 * Shortcuts:
 *   Ctrl/Cmd+K  — open command palette
 *   Ctrl/Cmd+N  — new chat (navigates to /chat)
 *   Ctrl/Cmd+Shift+O — new chat, also from inside the composer
 *   Ctrl/Cmd+1–9 — switch to nth conversation in the chat store
 *   Ctrl/Cmd+Shift+Space — start or stop voice input, as the microphone button on screen does
 *   Escape      — handled per-component; this composable does not capture it globally
 *
 * Call once from App.vue inside a component setup context.
 */
export function useGlobalShortcuts({ commandPaletteRef }: GlobalShortcutsOptions): void {
  const router = useRouter()
  const chatStore = useChatStore()

  // Loaded on use, because this composable is part of the app's first load.
  const chatController = async () => (await import('@/models/controllers')).useChatController()

  // The page first, then the chat: the open chat is saved as that of the page on screen, so on a company's CEO
  // page a personal chat would replace the company's (#24031). False when the way did not end on /chat.
  async function openChatPage(): Promise<boolean> {
    try {
      await router.push('/chat')
    } catch (error) {
      logger.error('Could not open the chat page:', error)
    }
    return router.currentRoute.value.path === '/chat'
  }

  async function switchToNumbered(index: number): Promise<void> {
    // Neither an unlisted chat nor a company's opens on the personal /chat (#23167, #24031)
    const chosen = chatStore.sessions.filter((s) => !s.unlisted && !s.companyId)[index]?.id
    if (!chosen) return
    logger.debug(`switching to session ${index}`)
    if (!(await openChatPage())) return
    try {
      await (await chatController()).switchToSession(chosen) // the controller's: it loads the messages too (#24051)
    } catch (error) {
      logger.error('Could not open the chat:', error)
    }
  }

  // Ctrl/Cmd+K — command palette
  useCommandPaletteHotkey(() => {
    logger.debug('Ctrl/Cmd+K: opening command palette')
    commandPaletteRef.value?.open()
  })

  // Ctrl/Cmd+N and Ctrl/Cmd+Shift+O — new chat. The second is the one the Chat mockup shows on the
  // New chat button (#18243); it also works while the composer has focus.
  const newChat = async (): Promise<void> => {
    logger.debug('new chat shortcut')
    if (!(await openChatPage())) return
    try {
      // The controller's: the server has the chat too, so a file can go to it before the first message.
      await (await chatController()).createNewSession()
    } catch (error) {
      logger.error('Could not start a new chat:', error) // the controller tells the person when the server refused
    }
  }
  useKeyboardShortcut('ctrl+n', newChat, { preventDefault: true })
  useKeyboardShortcut('meta+n', newChat, { preventDefault: true })
  useKeyboardShortcut('ctrl+shift+o', newChat, { preventDefault: true, allowInInput: true })
  useKeyboardShortcut('meta+shift+o', newChat, { preventDefault: true, allowInInput: true })

  // Ctrl/Cmd+Shift+Space — voice input (#20100). A held key acts once; without a microphone button that can be
  // reached the keys are left alone.
  const voiceInput = (event: KeyboardEvent): void => {
    if (event.repeat) return
    swallowSpaceRelease()
    pressVoiceControl()
  }
  const voiceKeys = { preventDefault: true, allowInInput: true, condition: () => voiceControl() !== null }
  useKeyboardShortcut('ctrl+shift+ ', voiceInput, voiceKeys)
  useKeyboardShortcut('meta+shift+ ', voiceInput, voiceKeys)

  // Ctrl/Cmd+1–9 — switch to numbered conversation
  for (let i = 1; i <= 9; i++) {
    const digit = String(i)
    const index = i - 1

    useKeyboardShortcut(`ctrl+${digit}`, () => switchToNumbered(index), { preventDefault: true })
    useKeyboardShortcut(`meta+${digit}`, () => switchToNumbered(index), { preventDefault: true })
  }
}
