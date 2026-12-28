// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Sending the composer's draft (#18243, moved unchanged in behaviour out of ChatInput.vue): the
 * send options (knowledge #249, extended thinking GH#8993, reasoning effort #9460, model override
 * #11585, uploaded file ids #20195), the Overseer route (#690) with its fall-back to the normal
 * flow, and restoring the draft when the send throws.
 */
import { computed, inject, ref, watch, type Ref } from 'vue'
import { useChatStore } from '@/stores/useChatStore'
import { useChatController } from '@/models/controllers'
import { usePreferences } from '@/composables/usePreferences'
import { useVoiceOutput } from '@/composables/useVoiceOutput'
import { usesCanonicalRoute } from '@/utils/conversationFileUpload'
import { createLogger } from '@/utils/debugUtils'
import { MAX_CHARACTERS } from './useComposerInput'
import { cancelDraftAdoption, expectDraftAdoption, useChatKnowledge } from './useChatKnowledge'

const logger = createLogger('ChatInput')
const LOG_PREVIEW_CHARS = 50

export interface ComposerSendDeps {
  messageText: Ref<string>
  attachedFiles: Ref<File[]>
  serverFileIds: (files: File[]) => string[]
  /** The attachment list the open chat uses, and a way to put files back into one chat's list. */
  chatKey: () => string
  restoreFiles: (chat: string, files: File[]) => void
  isVoiceRecording: Ref<boolean>
  /** Files are still uploading: a send now would leave them out. */
  hasPendingUploads: Ref<boolean>
  resetTextareaHeight: () => void
  thinking: { enabled: Ref<boolean>; budgetTokens: Ref<number> }
  /** The per-request model/provider override (empty when "auto"). */
  overrideFields: { readonly value: object }
}

/**
 * The text of a failed send goes back to the chat it was sent from: at once when that chat is open, else when it
 * is opened again. In another chat's draft it would go out to that chat with the next Send. When the chat it was
 * meant for was never made (no `chat`), no transcript shows it either: it goes to the open draft rather than nowhere.
 */
function useReturnedText(messageText: Ref<string>, chatKey: () => string) {
  const waiting = new Map<string, string>()
  const join = (...parts: Array<string | undefined>): string => parts.filter(Boolean).join('\n')

  watch(chatKey, (chat) => {
    messageText.value = join(waiting.get(chat), messageText.value)
    waiting.delete(chat)
  })
  return (chat: string, text: string): void => {
    if (!chat || chat === chatKey()) messageText.value = join(text, messageText.value) // ahead of a next draft
    else waiting.set(chat, join(waiting.get(chat), text))
  }
}

export function useComposerSend(deps: ComposerSendDeps) {
  const store = useChatStore()
  const controller = useChatController()
  const { unlockAudio } = useVoiceOutput()
  const { enabled: useKnowledge } = useChatKnowledge()
  const { reasoningEffort } = usePreferences()
  // Issue #690: Overseer state is provided by ChatInterface
  const overseerEnabled = inject<Ref<boolean>>('overseerEnabled', ref(false))
  const submitOverseerQuery = inject<(query: string) => Promise<boolean>>('submitOverseerQuery', async () => false)

  const returnText = useReturnedText(deps.messageText, deps.chatKey)

  const isSending = ref(false)
  /** The draft itself is one that can go out: not empty, and not over the limit (#22202: it is never cut). */
  const isSendable = computed(() => deps.messageText.value.trim().length > 0 && deps.messageText.value.length <= MAX_CHARACTERS)
  // While a reply streams the next message can be written, not sent: Send is Stop then
  const isBusy = computed(() => isSending.value || store.isTyping || deps.isVoiceRecording.value || deps.hasPendingUploads.value)
  const canSend = computed(() => isSendable.value && !isBusy.value)

  function sendOptionsFor(attachmentIds: string[]): Record<string, unknown> {
    return {
      attachments: attachmentIds,
      use_knowledge: useKnowledge.value, // Issue #249: RAG toggle
      ...(deps.thinking.enabled.value ? { thinking_enabled: true, thinking_budget_tokens: deps.thinking.budgetTokens.value } : {}),
      // #9460/#9471: omit 'auto' so the request stays inert
      ...(reasoningEffort.value !== 'auto' ? { reasoning_effort: reasoningEffort.value } : {}),
      ...deps.overrideFields.value, // #11585: empty when "auto"
    }
  }

  /** Issue #690: through the Overseer unless the turn carries files (#20195); fall back to the normal flow. */
  async function dispatch(message: string, options: Record<string, unknown>, attachmentIds: string[]): Promise<void> {
    if (usesCanonicalRoute(overseerEnabled.value, attachmentIds)) {
      await controller.sendMessage(message, options)
      return
    }
    logger.info('[ChatInput] Sending via Overseer Agent:', message.substring(0, LOG_PREVIEW_CHARS))
    // The user's message appears immediately; the overseer answers over the WebSocket.
    // the chat may change during the awaits below: the duplicate is removed from the chat it was added to
    // #23167: a restored id the list lacks (a company chat on /chat) gets a new chat, as the controller send does
    const shownIn = store.currentSession?.id ?? (await controller.createNewSession())
    const shownId = store.addMessage({ content: message, sender: 'user', status: 'sent', type: 'message' }, shownIn)
    if (await submitOverseerQuery(message)) return
    logger.warn('[ChatInput] Overseer submission failed, falling back to normal flow')
    // the controller adds the user turn itself: drop ours so the fall-back yields exactly one
    if (shownId) store.deleteMessage(shownId, shownIn)
    await controller.sendMessage(message, options)
  }

  /** Where a send belongs: the chat it started in or, when it started with none, the one it created. */
  function trackHome(): () => string {
    const startedIn = deps.chatKey()
    if (store.currentSession) return () => startedIn
    const known = new Set(store.sessions.map((session) => session.id))
    // New chats go on top, so the one this send made is the lowest of them: another may have been started since
    return () => store.sessions.filter((session) => !known.has(session.id)).pop()?.id ?? startedIn
  }

  /** True once the turn was dispatched; false when it could not start or failed (the draft is then restored). */
  async function sendMessage(): Promise<boolean> {
    if (!canSend.value) return false
    unlockAudio() // Issue #1146: TTS needs an AudioContext unlocked from a user gesture
    const message = deps.messageText.value.trim()
    const files = [...deps.attachedFiles.value]
    const homeChat = trackHome() // a failed send returns its text and files here, not to whichever chat is open by then
    deps.messageText.value = '' // cleared immediately for better UX
    deps.attachedFiles.value = []
    deps.resetTextareaHeight()
    isSending.value = true
    const attachmentIds = deps.serverFileIds(files) // #20195: the server ids, never browser File objects
    if (!store.currentSession) expectDraftAdoption() // this send creates the chat the draft choice belongs to
    try {
      await dispatch(message, sendOptionsFor(attachmentIds), attachmentIds)
      return true
    } catch (error) {
      logger.error('Failed to send message:', error)
      returnText(homeChat(), message)
      deps.restoreFiles(homeChat(), files) // ahead of a file that finished uploading meanwhile
      return false
    } finally {
      isSending.value = false
      if (!store.currentSession) cancelDraftAdoption() // no chat was created, failed or not
    }
  }

  return { isSending, canSend, sendMessage }
}
