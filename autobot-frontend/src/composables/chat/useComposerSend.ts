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
import { computed, inject, ref, type Ref } from 'vue'
import { useChatStore } from '@/stores/useChatStore'
import { useChatController } from '@/models/controllers'
import { usePreferences } from '@/composables/usePreferences'
import { useVoiceOutput } from '@/composables/useVoiceOutput'
import { usesCanonicalRoute } from '@/utils/conversationFileUpload'
import { createLogger } from '@/utils/debugUtils'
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

export function useComposerSend(deps: ComposerSendDeps) {
  const store = useChatStore()
  const controller = useChatController()
  const { unlockAudio } = useVoiceOutput()
  const { enabled: useKnowledge } = useChatKnowledge()
  const { reasoningEffort } = usePreferences()
  // Issue #690: Overseer state is provided by ChatInterface
  const overseerEnabled = inject<Ref<boolean>>('overseerEnabled', ref(false))
  const submitOverseerQuery = inject<(query: string) => Promise<boolean>>('submitOverseerQuery', async () => false)

  const inFlight = ref(0)
  const overseerChat = ref<string>() // the chat whose Overseer query is being submitted
  // #16805: a new message may replace a running reply, but only once the server has answered the one before it in
  // this chat: until then there may be no turn to replace. Closed too while a chat is being created.
  const isSending = computed(() => {
    if (inFlight.value === 0) return false
    const chat = store.currentSession
    if (!chat || overseerChat.value === chat.id) return true
    // an Overseer query replaces no turn, so it waits for the running reply
    if (store.isTyping && !usesCanonicalRoute(overseerEnabled.value, deps.serverFileIds(deps.attachedFiles.value))) return true
    return chat.messages?.filter((m) => m.sender === 'user').at(-1)?.status === 'sending'
  })
  const canSend = computed(
    () => deps.messageText.value.trim().length > 0 && !isSending.value && !deps.isVoiceRecording.value && !deps.hasPendingUploads.value,
  )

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
    overseerChat.value = shownIn
    try {
      if (await submitOverseerQuery(message)) return
    } finally {
      overseerChat.value = undefined
    }
    logger.warn('[ChatInput] Overseer submission failed, falling back to normal flow')
    // the controller adds the user turn itself: drop ours so the fall-back yields exactly one
    if (shownId) store.deleteMessage(shownId, shownIn)
    await controller.sendMessage(message, options)
  }

  /** True once the turn was dispatched; false when it could not start or failed (the draft is then restored). */
  async function sendMessage(): Promise<boolean> {
    if (!canSend.value) return false
    unlockAudio() // Issue #1146: TTS needs an AudioContext unlocked from a user gesture
    const message = deps.messageText.value.trim()
    const files = [...deps.attachedFiles.value]
    const filesChat = deps.chatKey() // a failed send returns the files here, not to whichever chat is open by then
    deps.messageText.value = '' // cleared immediately for better UX
    deps.attachedFiles.value = []
    deps.resetTextareaHeight()
    inFlight.value++
    const attachmentIds = deps.serverFileIds(files) // #20195: the server ids, never browser File objects
    if (!store.currentSession) expectDraftAdoption() // this send creates the chat the draft choice belongs to
    try {
      await dispatch(message, sendOptionsFor(attachmentIds), attachmentIds)
      return true
    } catch (error) {
      logger.error('Failed to send message:', error)
      if (!deps.messageText.value) deps.messageText.value = message // never over a newer draft (#16805)
      deps.restoreFiles(filesChat, files) // ahead of a file that finished uploading meanwhile
      return false
    } finally {
      inFlight.value--
      if (!store.currentSession) cancelDraftAdoption() // no chat was created, failed or not
    }
  }

  return { isSending, canSend, sendMessage }
}
