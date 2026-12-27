<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  CEO Chat (#11690): 1:1 with the general assistant. Renders the shared
  ChatInterface and scopes the conversation to this company by (a) setting
  chatStore.activeChatContext = { company_id } so the backend teaches + executes
  the company's LLC tools on the normal /chat streaming path, and (b) switching
  to a per-company session so each company's history is ISOLATED from /chat and
  from other companies. The personal /chat session is restored on leave, and
  the scope is cleared — so the general assistant is never touched.
-->
<template>
  <div class="h-full">
    <div v-if="!companyId" class="flex h-full items-center justify-center text-autobot-text-muted">
      {{ $t('llc.ceoChat.selectCompany') }}
    </div>
    <!-- In place of the chat: a message sent now would start a chat outside this company -->
    <BaseAlert v-else-if="openFailed" variant="error" class="m-5" :message="$t('llc.ceoChat.openFailed')" data-testid="ceo-chat-open-failed">
      <template #actions>
        <BaseButton variant="secondary" size="sm" @click="retry">{{ $t('common.retry') }}</BaseButton>
      </template>
    </BaseAlert>
    <!-- Nor before the company's chat is known: a message sent now would go to another one (#24024) -->
    <div v-else-if="!opened" class="flex h-full items-center justify-center gap-2.5 text-autobot-text-muted" role="status" data-testid="ceo-chat-opening">
      <BaseSpinner size="sm" />
      {{ $t('llc.ceoChat.opening') }}
    </div>
    <ChatInterface v-else />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { BaseAlert, BaseButton, BaseSpinner } from '@autobot/ui'
import ChatInterface from '@/components/chat/ChatInterface.vue'
import { useChatStore } from '@/stores/useChatStore'
import { useChatController } from '@/models/controllers'
import { beginCompanyVisit } from '@/models/controllers/createdSession'
import { saysChatIsGone } from '@/models/controllers/companyRefusal'
import { companySessionKey, PERSONAL_SESSION_KEY, readSurfaceSession, readSurfaceSessionOrUnknown } from '@/stores/chatSurfaceSession'
import { chatRepository } from '@/models/repositories'
import i18n from '@/i18n'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('CeoChatView')
const route = useRoute()
const companyId = computed(() => (route.params.companyId as string) ?? '')

let scoped = false
const openFailed = ref(false)
// The open chat is this company's own. Loading its messages comes after: a message may already be sent to it.
const opened = ref(false)
const chatStore = useChatStore()
const controller = useChatController()

// Each company's CEO session id is persisted under its own key (chatSurfaceSession.ts, #23167), so it survives a
// reload and is never mixed with the personal /chat session or another company's.

/**
 * Open the saved CEO chat. The list on screen is not the authority (the general list excludes CEO chats and is
 * replaced on /chat), so a saved id missing from it is asked of the backend: false only when the backend says it
 * is gone or refused (403/404; HttpError.status); any other failure throws, so a replacement is never created
 * over a saved chat. True also when the visit ended during the lookup (`isCurrent` false): nothing is applied.
 */
async function openSavedSession(saved: string, company: string, isCurrent: () => boolean): Promise<boolean> {
  const held = chatStore.sessions.find((s) => s.id === saved)
  if (held?.companyId && held.companyId !== company) return false // another company's: its messages are not shown here
  // An `unlisted` one is asked for each time: no list could have said that it is gone.
  if (!held || held.unlisted) {
    try {
      await chatRepository.getChatMessages(saved)
    } catch (err) {
      if (!saysChatIsGone(err)) throw err
      if (!isCurrent()) return true // a newer visit may have the chat open, and asks for itself
      chatStore.sessions = chatStore.sessions.filter((s) => s.id !== saved)
      return false
    }
    if (!isCurrent()) return true
  }
  // Adds it, or completes the one held. `unlisted`: the list route leaves CEO chats out, so a list without this
  // chat must not close or copy it (#24031); a list that does hold it takes the mark away.
  chatStore.importSession({ id: saved, title: ceoTitle(company), messages: [], isActive: false, companyId: company, unlisted: true })
  opened.value = true
  await controller.switchToSession(saved)
  return true
}

const ceoTitle = (company: string) => i18n.global.t('llc.ceoChat.sessionTitle', { company })

// Bumped by every enter and every leave: an enter whose awaits resolve after the visit ended (another company, or
// /chat) applies nothing, or it would select its chat under the surface now shown.
let generation = 0

async function enterScope(id: string) {
  if (!id) return
  const mine = ++generation
  const isCurrent = () => mine === generation
  // A create is superseded only by a newer visit to ITS company (#23189), never by leaving: a one-way departure
  // keeps the late chat as that company's saved one (#23167).
  const isNewestVisit = beginCompanyVisit(id)
  chatStore.setActiveChatContext({ company_id: id })
  scoped = true
  openFailed.value = false
  opened.value = false
  try {
    // Throws on a failed storage read (unlike prime/leave, which have no way to report it): a replacement must
    // never be created over a saved chat that merely could not be read.
    const saved = readSurfaceSession(companySessionKey(id))
    if (saved && (await openSavedSession(saved, id, isCurrent))) return
    if (!isCurrent()) return
    // #12685: stamp first-class tenancy scoping (company_id/session_kind) on the session, not just the display
    // title — the backend filters GET /api/chat/sessions on these fields so this company's CEO chat does not
    // leak into the operator's general chat list or another company's. The store keeps a late result with the
    // surface that asked (createNewSession's origin surface); a later visit to this same company supersedes
    // the create (#23189): it is then listed but neither opened nor saved. Leaving alone does not.
    await controller.createNewSession(ceoTitle(id), { company_id: id, session_kind: 'agent' }, isNewestVisit)
    if (isCurrent()) opened.value = true
  } catch (err) {
    logger.error('Failed to open company CEO session', err)
    if (isCurrent()) openFailed.value = true
  }
}

// `restore` is false when moving to another company: its own session is entered next, not the personal one.
async function leaveScope(restore = true) {
  generation++ // ends any enter still awaiting
  if (!scoped) return
  scoped = false
  chatStore.setActiveChatContext({})
  // Restore the personal /chat session (its own key) so CEO history never bleeds into /chat.
  if (!restore) return
  // Synchronously, before /chat mounts: the company-scoped list on /llc usually lacks the personal chat, so a
  // switch that waited on the list would leave the CEO id open on /chat (#23167).
  const personal = readSurfaceSessionOrUnknown(PERSONAL_SESSION_KEY)
  chatStore.currentSessionId = personal
  if (personal && chatStore.sessions.some((s) => s.id === personal)) {
    try {
      await controller.switchToSession(personal)
    } catch (err) {
      logger.error('Failed to restore prior chat session', err)
    }
  }
}

// Before ChatInterface renders: the open chat is this company's own (or none), never the personal one the store
// still holds from /chat, whose requests would carry this company and be refused (#23167).
function primeCompanySession(id: string) {
  chatStore.currentSessionId = id ? readSurfaceSessionOrUnknown(companySessionKey(id)) : null
}
primeCompanySession(companyId.value)

function retry() {
  primeCompanySession(companyId.value)
  void enterScope(companyId.value)
}

onMounted(() => enterScope(companyId.value))
watch(companyId, async (id) => {
  await leaveScope(false)
  primeCompanySession(id)
  await enterScope(id)
})
onBeforeUnmount(() => {
  void leaveScope()
})
</script>
