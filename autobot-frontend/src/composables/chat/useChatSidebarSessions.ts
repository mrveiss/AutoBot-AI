// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * useChatSidebarSessions -- the session-list state and actions of the chat sidebar (#18243),
 * moved out of ChatSidebar.vue unchanged in behaviour: title search, multi-select with bulk
 * delete, rename, share, and single delete with the file-stats and knowledge-fact preview.
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { useBatchSelection } from '@/composables/useBatchSelection'
import { useNotificationBus } from '@/composables/useNotificationBus'
import { useChatStore, type ChatSession } from '@/stores/useChatStore'
import { useChatController } from '@/models/controllers'
import type { FileStats } from '@/composables/useConversationFiles'
import { mapFileList, type BackendFileList } from '@/utils/conversationFileList'
import type { SessionFact } from '@/models/repositories/ChatRepository'
import ApiClient from '@/utils/ApiClient'
import { chatFilesKept, describeChatFilesKept } from '@/utils/chatFilesKept'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('ChatSidebar')

type FileAction = 'delete' | 'transfer_kb' | 'transfer_shared'

/** The most facts the preserve route takes in one request. */
const PRESERVE_BATCH = 100
const batches = <T>(items: T[]): T[][] =>
  Array.from({ length: Math.ceil(items.length / PRESERVE_BATCH) }, (_, i) =>
    items.slice(i * PRESERVE_BATCH, (i + 1) * PRESERVE_BATCH),
  )

const isKept = (fact: SessionFact): boolean => fact.important || fact.preserve

/** A ticked fact was not confirmed as kept, so the chat was not deleted (#24251). */
class FactsNotKept extends Error {}

export function useChatSidebarSessions() {
  const { t } = useI18n()
  const store = useChatStore()
  const controller = useChatController()
  const { confirm } = useConfirmDialog()
  const { showToast } = useNotificationBus()

  /** Title shown for a session: its title, else its first user message, else a short id. */
  function getSessionPreview(session: ChatSession): string {
    const fallback = t('chat.sidebar.untitledChat', { id: session.id.slice(-8) })
    if (session.messages.length === 0) return fallback
    const first = session.messages.find((m) => m.sender === 'user')
    if (!first) return session.title || fallback
    return first.content.slice(0, 30) + (first.content.length > 30 ? '...' : '')
  }

  // GH#8987: client-side filter by title over the loaded sessions; archived folders' chats stay searchable.
  const searchQuery = ref('')
  // #16905: inside Company OS (CeoChatView sets activeChatContext.company_id) the list is a positive filter on
  // that company's chats and there is no Unassigned group; the general chat sidebar sets no context and is unchanged.
  const companyOsId = computed(() =>
    String(store.activeChatContext?.company_id ?? '').toLowerCase(),
  )
  const inSurface = (s: ChatSession): boolean =>
    companyOsId.value
      ? !s.unassigned && String(s.companyId ?? '').toLowerCase() === companyOsId.value
      : !s.unlisted // #24031: it opens on its own page only
  /** How many chats the list holds without the search. */
  const listedCount = computed(() => store.sessions.filter((s) => !s.unassigned && inSurface(s)).length)
  const filteredSessions = computed(() => {
    const q = searchQuery.value.trim().toLowerCase()
    const matches = (s: ChatSession) =>
      !q || (s.title || getSessionPreview(s)).toLowerCase().includes(q)
    return store.sessions.filter((s) => !s.unassigned && inSurface(s) && matches(s))
  })
  // #21997: chats that carry no company stay apart, in the Unassigned group, until a person assigns one.
  const unassignedSessions = computed(() => {
    if (companyOsId.value) return []
    const q = searchQuery.value.trim().toLowerCase()
    return store.sessions.filter(
      (s) => s.unassigned && (!q || (s.title || getSessionPreview(s)).toLowerCase().includes(q)),
    )
  })
  const clearSearch = (): void => {
    searchQuery.value = ''
  }

  // Multi-select
  const selectionMode = ref(false)
  const sessionSelection = useBatchSelection<ChatSession, string>(
    () => store.sessions,
    (s) => s.id,
  )
  const enableSelectionMode = (): void => {
    selectionMode.value = true
    sessionSelection.clear()
  }
  const cancelSelection = (): void => {
    selectionMode.value = false
    sessionSelection.clear()
  }

  async function deleteSelectedSessions(): Promise<void> {
    const count = sessionSelection.selectedCount.value
    if (count === 0) return
    const confirmed = await confirm({
      title: t('common.confirm'),
      message: t('chat.sidebar.confirmDeleteSelected', { count }),
    })
    if (!confirmed) return
    // In parallel: one call per session, not N sequential round trips.
    await Promise.allSettled(
      Array.from(sessionSelection.selected.value).map((id) => controller.deleteChatSession(id)),
    )
    cancelSelection()
  }

  // Rename
  const showEditModal = ref(false)
  const editingName = ref('')
  const editingSession = ref<ChatSession | null>(null)

  // The dialog's text field carries `data-autofocus`, so BaseModal's initial focus lands on it.
  function editSessionName(session: ChatSession): void {
    editingSession.value = session
    editingName.value = session.title || ''
    showEditModal.value = true
  }
  function cancelEdit(): void {
    showEditModal.value = false
    editingSession.value = null
    editingName.value = ''
  }
  function saveSessionName(): void {
    if (editingSession.value)
      controller.updateSessionTitle(editingSession.value.id, editingName.value)
    cancelEdit()
  }

  // Share (Issue #689)
  const showShareDialog = ref(false)
  const shareTargetSessionId = ref<string | null>(null)
  function openShareDialog(sessionId: string): void {
    shareTargetSessionId.value = sessionId
    showShareDialog.value = true
  }
  function handleShareComplete(result: Record<string, unknown>): void {
    showShareDialog.value = false
    shareTargetSessionId.value = null
    const sharedWith = (result?.shared_with as string[]) || []
    showToast(t('chat.sidebar.sharedSuccess', { count: sharedWith.length }), 'success')
  }

  // Delete, with the file-stats and knowledge-fact preview (Issue #547)
  const showDeleteDialog = ref(false)
  const deleteTargetSessionId = ref<string | null>(null)
  const deleteFileStats = ref<FileStats | null>(null)
  const deleteKBFacts = ref<SessionFact[] | null>(null)
  const kbFactsLoading = ref(false)
  /** True when the file or knowledge preview failed to load: a failure, not an empty result. */
  const deletePreviewFailed = ref(false)
  /** Facts this dialog asked to mark as kept: a partly failed request may have marked some of them. */
  const askedToKeep = new Set<string>()
  /** Counts failed deletes, so the dialog ends its busy state and keeps what was chosen (#24161). */
  const deleteFailures = ref(0)

  function resetDeleteDialog(): void {
    showDeleteDialog.value = false
    deleteTargetSessionId.value = null
    deleteFileStats.value = null
    deleteKBFacts.value = null
  }

  async function deleteSession(sessionId: string): Promise<void> {
    deleteTargetSessionId.value = sessionId
    kbFactsLoading.value = true
    deletePreviewFailed.value = false
    deleteKBFacts.value = null
    askedToKeep.clear()
    const [files, facts] = await Promise.allSettled([
      // #20195: the list response is adapted to the dialog's stats shape
      ApiClient.call('get', '/api/conversation-files/conversation/{session_id}/list', {
        path: { session_id: sessionId },
      }).then((data) => (data ? mapFileList(data as BackendFileList, '').stats : null)),
      controller.getSessionFacts(sessionId),
    ])
    // A newer deleteSession retargeted the dialog while this one loaded: its previews are not ours to publish.
    if (deleteTargetSessionId.value !== sessionId) return
    publishPreview(files, facts)
    showDeleteDialog.value = true
  }

  function publishPreview(
    files: PromiseSettledResult<FileStats | null>,
    facts: PromiseSettledResult<{ facts?: SessionFact[] } | null | undefined>,
  ): void {
    if (files.status === 'rejected')
      logger.warn('Failed to fetch file stats, proceeding without file info:', files.reason)
    if (facts.status === 'rejected') logger.warn('Failed to fetch KB facts:', facts.reason)
    deletePreviewFailed.value = files.status === 'rejected' || facts.status === 'rejected'
    if (deletePreviewFailed.value) showToast(t('chat.sidebar.previewFailed'), 'warning')
    deleteFileStats.value = files.status === 'fulfilled' ? files.value : null
    deleteKBFacts.value = facts.status === 'fulfilled' ? facts.value?.facts || null : null
    kbFactsLoading.value = false
  }
  function deleteCurrentSession(): void {
    if (store.currentSessionId) void deleteSession(store.currentSessionId)
  }

  /**
   * Issue #547: keep the facts the user ticked; one that was kept before needs no request.
   * #24251: a fact that is not marked would go with the chat. So any mark that is not confirmed, refused or
   * without an answer, throws and the chat is not deleted.
   */
  async function preserveFacts(sessionId: string, factIds: string[]): Promise<void> {
    const kept = new Set((deleteKBFacts.value ?? []).filter(isKept).map((f) => f.id))
    const toMark = factIds.filter((id) => !kept.has(id))
    for (const id of toMark) askedToKeep.add(id)
    for (const batch of batches(toMark)) {
      if (!(await markedAll(sessionId, batch))) throw new FactsNotKept()
    }
  }

  /** The ids of the chat's facts that are stored as kept right now. */
  async function keptNow(sessionId: string): Promise<Set<string>> {
    const stored = await controller.getSessionFacts(sessionId)
    return new Set((stored?.facts ?? []).filter(isKept).map((f) => f.id))
  }

  /**
   * After a partly failed request: show the facts as they are stored now (one may be gone), and ask to release
   * only those that are stored as kept.
   */
  async function refreshFacts(sessionId: string): Promise<void> {
    const facts = (await controller.getSessionFacts(sessionId))?.facts ?? []
    if (deleteTargetSessionId.value !== sessionId) return
    const kept = new Set(facts.filter(isKept).map((f) => f.id))
    for (const id of [...askedToKeep]) if (!kept.has(id)) askedToKeep.delete(id)
    deleteKBFacts.value = facts
  }

  /** Whether the server confirmed the mark of every fact in *factIds*. */
  async function markedAll(sessionId: string, factIds: string[]): Promise<boolean> {
    try {
      const result = await controller.preserveSessionFacts(sessionId, factIds, true)
      if (result.errors) logger.warn('Some facts could not be preserved:', result.errors)
      if ((result.updated_count ?? 0) >= factIds.length) return true
      await refreshFacts(sessionId)
    } catch (error) {
      logger.error('Failed to preserve facts, the chat is not deleted:', error)
    }
    return false
  }

  /**
   * #24251: only the facts ticked now are kept. One marked before (already, or by a refused confirm)
   * and no longer ticked is unmarked first. When a release is refused, the stored facts decide: one that is still
   * kept throws and the chat is not deleted; one that carries no mark, or is gone, needed no release.
   */
  async function releaseUntickedFacts(sessionId: string, ticked: string[]): Promise<void> {
    const marked = (deleteKBFacts.value ?? []).filter(
      (f) => !ticked.includes(f.id) && (isKept(f) || askedToKeep.has(f.id)),
    )
    for (const batch of batches(marked)) {
      const ids = batch.map((f) => f.id)
      const result = await controller.preserveSessionFacts(sessionId, ids, false)
      if ((result.updated_count ?? 0) < ids.length) {
        const kept = await keptNow(sessionId)
        if (ids.some((id) => kept.has(id))) throw new Error('Some unticked facts are still marked as kept')
      }
      for (const fact of batch) Object.assign(fact, { important: false, preserve: false })
      for (const id of ids) askedToKeep.delete(id)
    }
  }

  /** The strings count chats (singular or plural), and this flow deletes exactly one (#21996). */
  function toastDeleted(total: number, preserved: number): void {
    const count = 1
    const deleted = total - preserved
    const say = (key: string) => showToast(t(key, { count }, count), 'success')
    if (total === 0) return say('chat.sidebar.deletedSuccess')
    if (preserved > 0 && deleted > 0) return say('chat.sidebar.deletedWithFactsMixed')
    if (deleted > 0) return say('chat.sidebar.deletedWithFactsRemoved')
    say('chat.sidebar.deletedWithFactsPreserved')
  }

  async function handleDeleteConfirm(
    fileAction: string,
    fileOptions: Record<string, unknown> | undefined,
    selectedFactIds: string[] = [],
  ): Promise<void> {
    const sessionId = deleteTargetSessionId.value
    if (!sessionId) return
    try {
      await releaseUntickedFacts(sessionId, selectedFactIds)
      await preserveFacts(sessionId, selectedFactIds)
      await controller.deleteChatSession(sessionId, fileAction as FileAction, fileOptions)
      // Every ticked fact is confirmed as kept here, or the chat would not have been deleted.
      toastDeleted(deleteKBFacts.value?.length || 0, selectedFactIds.length)
      resetDeleteDialog()
    } catch (error) {
      logger.error('Failed to delete session:', error)
      const kept = chatFilesKept(error)
      const reason = error instanceof FactsNotKept ? 'chat.sidebar.preserveFailed' : 'chat.sidebar.deleteFailed'
      showToast(kept ? describeChatFilesKept(kept, t) : t(reason), 'error')
      deleteFailures.value += 1
    }
  }

  return {
    getSessionPreview,
    searchQuery,
    filteredSessions, listedCount,
    unassignedSessions,
    clearSearch,
    selectionMode,
    sessionSelection,
    enableSelectionMode,
    cancelSelection,
    deleteSelectedSessions,
    showEditModal,
    editingName,
    editSessionName,
    saveSessionName,
    cancelEdit,
    showShareDialog,
    shareTargetSessionId,
    openShareDialog,
    handleShareComplete,
    showDeleteDialog,
    deleteTargetSessionId,
    deleteFileStats,
    deleteKBFacts,
    kbFactsLoading,
    deletePreviewFailed,
    deleteFailures,
    deleteSession,
    deleteCurrentSession,
    handleDeleteConfirm,
    handleDeleteCancel: resetDeleteDialog,
  }
}
