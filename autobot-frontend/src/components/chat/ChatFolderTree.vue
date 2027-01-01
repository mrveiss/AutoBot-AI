<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->

<!-- GH#8987: Folder tree shown in ChatSidebar, on the kit BaseTree (#23405).
     Supports create / rename / delete / pin / nest (max 3 levels).
     Sessions are displayed under their folder; assign them from the session context menu. -->
<template>
  <div>
    <BaseTree
      v-if="nodes.length"
      v-model:expanded="expanded"
      :selected="selectedKey"
      :items="nodes"
      :label="label ?? $t('chat.folders.folders')"
      :get-key="nodeKey"
      :get-label="nodeName"
      :get-name="spokenName"
      :get-children="nodeChildren"
      class="[--aui-tree-indent:0.75rem]"
      @update:selected="keepSelection"
      @activate="activate"
    >
      <template #node="{ item, level, expanded: open }">
        <ChatFolderNode
          :folder="item.folder"
          :session="item.session"
          :chat-count="item.chatCount"
          :level="level"
          :open="open || expanded.has(item.key)"
          :current="item.session?.id === currentSessionId"
          @expand="expand(item.key)"
        />
      </template>
    </BaseTree>

    <!-- Create root folder button -->
    <template v-if="!hideCreate">
      <BaseButton v-if="!creatingRoot" ref="newFolderButton" variant="ghost" size="xs" block @click="creatingRoot = true">
        <template #icon-left><Icon name="folder-plus" class="text-xs" /></template>
        {{ $t('chat.folders.newFolder') }}
      </BaseButton>
      <div v-else class="mt-1 flex items-center gap-1">
        <input
          ref="rootInput"
          v-model="rootFolderName"
          type="text"
          class="flex-1 text-xs px-2 py-1 border border-[var(--aui-color-border)] rounded bg-[var(--aui-color-surface)] focus:outline-none focus:ring-1 focus:ring-[var(--aui-color-focus-ring)]"
          :placeholder="$t('chat.folders.folderName')"
          @keydown.enter.prevent="$event.isComposing || $event.repeat || createRootFolder()"
          @keydown.escape="escapeRootCreate"
          @blur="cancelRootCreate"
        />
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, nextTick, watch } from 'vue'
import { BaseButton, BaseTree } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import ChatFolderNode from './ChatFolderNode.vue'
import { useFolderStore, type ChatFolder } from '@/stores/useFolderStore'
import type { ChatSession } from '@/stores/useChatStore'

/** One row: a folder, or (with `session`) a chat inside that folder. */
interface FolderTreeNode {
  key: string
  folder: ChatFolder
  session?: ChatSession
  // A folder's own chats plus those of its direct subfolders.
  chatCount?: number
  children?: FolderTreeNode[]
}

const props = defineProps<{
  sessions: ChatSession[]
  currentSessionId: string | null
  // The root folders to show; the store's unarchived ones unless given (the Archived section).
  roots?: ChatFolder[]
  label?: string
  hideCreate?: boolean
}>()

const emit = defineEmits<{
  'session-click': [sessionId: string]
}>()

const folderStore = useFolderStore()

function toNode(folder: ChatFolder): FolderTreeNode {
  const subfolders = folderStore.childrenOf(folder.id)
  const chatCount = subfolders.reduce((sum, child) => sum + child.session_ids.length, folder.session_ids.length)
  const folders = subfolders.map(toNode)
  const chats = props.sessions
    .filter((session) => folder.session_ids.includes(session.id))
    // A chat can sit in two folders, so its row is keyed by both.
    .map((session) => ({ key: `session:${folder.id}:${session.id}`, folder, session }))
  return { key: `folder:${folder.id}`, folder, chatCount, children: [...folders, ...chats] }
}

const nodes = computed(() => (props.roots ?? folderStore.rootFolders).map(toNode))

const nodeKey = (node: FolderTreeNode): string => node.key
const nodeName = (node: FolderTreeNode): string => node.session?.title ?? node.folder.name
const nodeChildren = (node: FolderTreeNode): FolderTreeNode[] | undefined => node.children

// A folder row holds action buttons, so it is named here: its name and the count it shows. A chat
// row holds none and is named by its content.
function spokenName(node: FolderTreeNode): string | undefined {
  if (node.session) return undefined
  return node.chatCount ? `${node.folder.name}, ${node.chatCount}` : node.folder.name
}

function chatRowKey(rows: FolderTreeNode[], sessionId: string): string | null {
  for (const row of rows) {
    const key = row.session?.id === sessionId ? row.key : chatRowKey(row.children ?? [], sessionId)
    if (key) return key
  }
  return null
}

// The selected row is the open chat's first one: choosing a folder never moves the selection.
const selectedKey = computed(() => (props.currentSessionId ? chatRowKey(nodes.value, props.currentSessionId) : null))
const keepSelection = (): void => {}

// A pinned folder starts open, decided once, when the folder is first seen.
const expanded = ref(new Set<string>())
const seen = new Set<string>()

watch(
  () => folderStore.folders.map((folder) => folder.id),
  () => {
    const fresh = folderStore.folders.filter((folder) => !seen.has(folder.id))
    fresh.forEach((folder) => seen.add(folder.id))
    const pinned = fresh.filter((folder) => folder.pinned).map((folder) => `folder:${folder.id}`)
    if (pinned.length) expanded.value = new Set([...expanded.value, ...pinned])
  },
  { immediate: true },
)

function expand(key: string): void {
  expanded.value = new Set([...expanded.value, key])
}

// Choosing a chat opens it; choosing a folder opens or closes it, as a click on its row always did.
function activate(node: FolderTreeNode): void {
  if (node.session) {
    emit('session-click', node.session.id)
    return
  }
  const next = new Set(expanded.value)
  if (!next.delete(node.key)) next.add(node.key)
  expanded.value = next
}

const creatingRoot = ref(false)
const rootFolderName = ref('')
const rootInput = ref<HTMLInputElement>()
const newFolderButton = ref<InstanceType<typeof BaseButton>>()

async function createRootFolder() {
  const input = rootInput.value
  const name = rootFolderName.value.trim()
  if (name) await folderStore.createFolder({ name, parent_id: null })
  const stayed = document.activeElement === input
  cancelRootCreate()
  if (stayed) focusNewFolderButton()
}

function cancelRootCreate() {
  rootFolderName.value = ''
  creatingRoot.value = false
}

function escapeRootCreate() {
  cancelRootCreate()
  focusNewFolderButton()
}

// The field is gone after Enter or Escape; focus goes back to the button that opened it.
function focusNewFolderButton() {
  nextTick(() => {
    if (document.activeElement === document.body) (newFolderButton.value?.$el as HTMLElement | undefined)?.focus()
  })
}

watch(creatingRoot, async (v) => {
  if (v) {
    await nextTick()
    rootInput.value?.focus()
  }
})
</script>
