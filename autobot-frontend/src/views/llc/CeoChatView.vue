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
    <ChatInterface v-else />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { useRoute } from 'vue-router'
import ChatInterface from '@/components/chat/ChatInterface.vue'
import { useChatStore } from '@/stores/useChatStore'
import { useChatController } from '@/models/controllers'
import { companySessionKey, PERSONAL_SESSION_KEY, readSurfaceSession } from '@/stores/chatSurfaceSession'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('CeoChatView')
const route = useRoute()
const companyId = computed(() => (route.params.companyId as string) ?? '')

let scoped = false
const chatStore = useChatStore()
const controller = useChatController()

// Each company's CEO session id is persisted under its own key (chatSurfaceSession.ts, #23167), so it survives a
// reload and is never mixed with the personal /chat session or another company's.
async function enterScope(id: string) {
  if (!id) return
  chatStore.setActiveChatContext({ company_id: id })
  scoped = true
  try {
    const mapped = readSurfaceSession(companySessionKey(id))
    if (mapped && chatStore.sessions.some((s) => s.id === mapped)) {
      await controller.switchToSession(mapped)
    } else {
      // #12685: stamp first-class tenancy scoping (company_id/session_kind) on
      // the session, not just the display title — the backend filters
      // GET /api/chat/sessions on these fields so this company's CEO chat
      // does not leak into the operator's general chat list or another
      // company's.
      await controller.createNewSession(`CEO · ${id}`, {
        company_id: id,
        session_kind: 'agent',
      })
    }
  } catch (err) {
    logger.error('Failed to open company CEO session', err)
  }
}

// `restore` is false when moving to another company: its own session is entered next, not the personal one.
async function leaveScope(restore = true) {
  if (!scoped) return
  scoped = false
  chatStore.setActiveChatContext({})
  // Restore the personal /chat session (its own key) so CEO history never bleeds into /chat.
  if (!restore) return
  // Synchronously, before /chat mounts: the company-scoped list on /llc usually lacks the personal chat, so a
  // switch that waited on the list would leave the CEO id open on /chat (#23167).
  const personal = readSurfaceSession(PERSONAL_SESSION_KEY)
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
  chatStore.currentSessionId = id ? readSurfaceSession(companySessionKey(id)) : null
}
primeCompanySession(companyId.value)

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
