<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->

<!--
  GH#8987: Content of one row of the chat folder tree: a folder, or a chat inside it. Nesting,
  open state, keyboard and ARIA are the kit BaseTree (#23405); this is its `node` slot.
-->
<template>
  <span
    v-if="session"
    class="flex flex-1 min-w-0 items-center gap-1 text-xs"
    :class="current ? 'font-semibold text-[var(--aui-color-text)]' : 'text-[var(--text2)]'"
  >
    <Icon name="comment-dots" class="text-xs shrink-0 opacity-60" />
    <span class="truncate flex-1">{{ session.title }}</span>
  </span>

  <span v-else class="flex flex-1 min-w-0 flex-col">
    <!-- Folder row -->
    <span class="group flex items-center gap-1 text-xs">
      <!-- Folder icon -->
      <Icon
        :name="open ? 'folder-open' : 'folder'"
        class="text-xs shrink-0"
        :class="folder.pinned ? 'text-[var(--aui-color-primary)]' : 'text-[var(--aui-color-text-muted)]'"
      />

      <!-- Folder name or inline edit -->
      <span v-if="!editing" class="flex-1 truncate text-[var(--aui-color-text)] text-xs leading-tight">
        {{ folder.name }}
      </span>
      <input
        v-else
        ref="editInput"
        v-model="editName"
        type="text"
        class="flex-1 text-xs px-1 border border-[var(--aui-color-primary)] rounded bg-[var(--aui-color-surface)] focus:outline-none"
        @keydown.enter.prevent="$event.isComposing || $event.repeat || saveRename()"
        @keydown.escape="escapeRename"
        @blur="cancelRename"
        @click.stop
      />

      <!-- Session count badge -->
      <span
        v-if="!editing && totalSessionCount > 0"
        class="text-xs text-[var(--aui-color-text-muted)] shrink-0"
      >
        {{ totalSessionCount }}
      </span>

      <!-- Folder actions (on hover) -->
      <span
        v-if="!editing"
        class="opacity-0 group-hover:opacity-100 focus-within:opacity-100 flex items-center gap-0.5 shrink-0 transition-opacity"
        @click.stop
      >
        <!-- Pin -->
        <BaseButton
          variant="ghost"
          size="xs"
          :aria-label="folder.pinned ? $t('chat.folders.unpin') : $t('chat.folders.pin')"
          :title="folder.pinned ? $t('chat.folders.unpin') : $t('chat.folders.pin')"
          @click="folderStore.togglePin(folder.id)"
        >
          <Icon name="thumbtack" class="text-xs" />
        </BaseButton>

        <!-- Add sub-folder (not on the third level: max depth 3) -->
        <BaseButton
          variant="ghost"
          size="xs"
          v-if="level < 3"
          :aria-label="$t('chat.folders.addSubfolder')"
          :title="$t('chat.folders.addSubfolder')"
          @click="startChildCreate"
        >
          <Icon name="folder-plus" class="text-xs" />
        </BaseButton>

        <!-- Rename -->
        <BaseButton
          variant="ghost"
          size="xs"
          :aria-label="$t('chat.folders.rename')"
          :title="$t('chat.folders.rename')"
          @click="startRename"
        >
          <Icon name="edit" class="text-xs" />
        </BaseButton>

        <!-- Archive / Unarchive -->
        <BaseButton
          variant="ghost"
          size="xs"
          :aria-label="folder.archived ? $t('chat.folders.unarchive') : $t('chat.folders.archive')"
          :title="folder.archived ? $t('chat.folders.unarchive') : $t('chat.folders.archive')"
          @click="folderStore.toggleArchive(folder.id)"
        >
          <Icon :name="folder.archived ? 'box-open' : 'archive'" class="text-xs" />
        </BaseButton>

        <!-- Delete -->
        <BaseButton
          variant="ghost"
          size="xs"
          :aria-label="$t('common.delete')"
          :title="$t('common.delete')"
          @click="deleteThisFolder"
        >
          <Icon name="trash" class="text-xs" />
        </BaseButton>
      </span>
    </span>

    <!-- Child folder creation input -->
    <span v-if="creatingChild" class="flex items-center gap-1 ps-4 py-0.5" @click.stop>
      <input
        ref="childInput"
        v-model="childFolderName"
        type="text"
        class="flex-1 text-xs px-2 py-0.5 border border-[var(--aui-color-border)] rounded bg-[var(--aui-color-surface)] focus:outline-none focus:ring-1 focus:ring-[var(--aui-color-focus-ring)]"
        :placeholder="$t('chat.folders.folderName')"
        @keydown.enter.prevent="$event.isComposing || $event.repeat || createChildFolder()"
        @keydown.escape="escapeChildCreate"
        @blur="cancelChildCreate"
      />
    </span>
  </span>
</template>

<script setup lang="ts">
import { ref, computed, nextTick } from 'vue'
import { useI18n } from 'vue-i18n'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { BaseButton } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { useFolderStore, type ChatFolder } from '@/stores/useFolderStore'
import type { ChatSession } from '@/stores/useChatStore'

const { t } = useI18n()
const { confirm } = useConfirmDialog()

const props = defineProps<{
  folder: ChatFolder
  session?: ChatSession
  level: number
  open: boolean
  current: boolean
}>()

const emit = defineEmits<{ expand: [] }>()

const folderStore = useFolderStore()

const editing = ref(false)
const editName = ref('')
const editInput = ref<HTMLInputElement>()
const creatingChild = ref(false)
const childFolderName = ref('')
const childInput = ref<HTMLInputElement>()
// The name being saved, and whether the field lost focus before the new name arrived.
let savingName: string | null = null
let leftWhileSaving = false

const childFolders = computed(() => folderStore.childrenOf(props.folder.id))

const totalSessionCount = computed(
  () => props.folder.session_ids.length + childFolders.value.reduce((acc, c) => acc + c.session_ids.length, 0)
)

function startRename() {
  editName.value = props.folder.name
  editing.value = true
  nextTick(() => editInput.value?.focus())
}

async function saveRename() {
  const row = rowOf(editInput.value)
  const name = editName.value.trim()
  leftWhileSaving = false
  if (name && name !== props.folder.name) {
    savingName = name
    await folderStore.updateFolder(props.folder.id, { name })
    savingName = null
  }
  editing.value = false
  if (!leftWhileSaving) returnFocus(row)
}

function cancelRename() {
  // A blur before the new name has arrived is the user leaving; after it, the re-sorted row moving.
  if (savingName !== null && props.folder.name !== savingName) leftWhileSaving = true
  editing.value = false
}

function escapeRename() {
  const row = rowOf(editInput.value)
  editing.value = false
  returnFocus(row)
}

const rowOf = (input?: HTMLInputElement) => input?.closest<HTMLElement>('[role="treeitem"]')

// A field closed from the keyboard hands focus back to its tree row, unless the user has moved on.
// After the re-render: a new name can re-sort the folders, and a moved row loses focus.
function returnFocus(row?: HTMLElement | null) {
  nextTick(() => {
    if (document.activeElement === document.body) row?.focus()
  })
}

async function deleteThisFolder() {
  if (!(await confirm({ title: t('common.confirm'), message: t('chat.folders.confirmDelete', { name: props.folder.name }) }))) return
  await folderStore.deleteFolder(props.folder.id)
}

function startChildCreate() {
  emit('expand')
  creatingChild.value = true
  nextTick(() => childInput.value?.focus())
}

async function createChildFolder() {
  const input = childInput.value
  const row = rowOf(input)
  const name = childFolderName.value.trim()
  if (name) await folderStore.createFolder({ name, parent_id: props.folder.id })
  const stayed = document.activeElement === input
  cancelChildCreate()
  if (stayed) returnFocus(row)
}

function escapeChildCreate() {
  const row = rowOf(childInput.value)
  cancelChildCreate()
  returnFocus(row)
}

function cancelChildCreate() {
  childFolderName.value = ''
  creatingChild.value = false
}
</script>
