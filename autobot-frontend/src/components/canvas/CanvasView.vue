<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss | Author: mrveiss -->
<template>
  <div
    class="flex flex-col h-full outline-none"
    tabindex="-1"
    @keydown="onKeydown"
  >
    <canvas-split-layout
      :variant="layoutVariant"
      :agent-content-badge="agentCellCount"
      @variant-changed="layoutVariant = $event"
    >
      <template #chat>
        <slot name="chat">
          <div class="flex items-center justify-center h-full text-autobot-text-secondary text-sm p-4">
            Chat panel — connect to chat interface via slot
          </div>
        </slot>
      </template>
      <template #canvas>
        <canvas-panel
          :canvas-id="canvasId"
          :auto-save="autoSave"
          :load-error="loadError"
          @retry-load="loadCanvas"
          @retry-stream="$emit('retry-stream', $event)"
          @retry-save="triggerRetrySave"
        />
      </template>
    </canvas-split-layout>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useCanvasStore } from '@/stores/useCanvasStore'
import { useCanvasAutoSave } from '@/composables/useCanvasAutoSave'
import { useCanvasWebSocket } from '@/composables/useCanvasWebSocket'
import { useApiClient } from '@/plugins/api'
import CanvasSplitLayout from './CanvasSplitLayout.vue'
import CanvasPanel from './CanvasPanel.vue'
import type { CanvasLayoutVariant } from '@/constants/canvas'
import { toDocument } from '@/utils/canvasWire'
import { createLogger } from '@/utils/debugUtils'
import { coalescedRead } from '@/utils/coalescedRead'

const logger = createLogger('CanvasView')

const props = defineProps<{ canvasId: string }>()

const emit = defineEmits<{
  'retry-stream': [cellId: string]
  'focus-chat': []
}>()

const store = useCanvasStore()
const layoutVariant = ref<CanvasLayoutVariant>('split')
const loadError = ref(false)
const api = useApiClient()

// The canvas whose document this view read successfully: the only one it may write. None while a
// load runs, after one failed, and once the view is gone.
let loadedId: string | null = null
let generation = 0
onUnmounted(() => {
  generation++
  loadedId = null
})

async function saveCanvas(canvasId: string): Promise<boolean> {
  if (canvasId !== loadedId) return false
  const mine = generation
  for (const { localId, request } of store.pendingWrites().created) {
    const cell = await api.call('post', '/api/canvas/{canvas_id}/cells', { path: { canvas_id: canvasId }, body: request })
    if (mine !== generation) return false
    store.adopt(localId, cell, request)
  }
  const { changed } = store.pendingWrites()
  if (!changed.length) return true
  await api.put(`/api/canvas/${canvasId}`, { cells: changed })
  if (mine !== generation) return false
  store.written(changed)
  return true
}

const autoSave = useCanvasAutoSave(saveCanvas)
const reread = coalescedRead(rereadCells)
let rereadOwed = false // a resync arrived while the document was not loaded
useCanvasWebSocket(props.canvasId, reread) // resync: read again (#24556)

// The store is shared by every canvas: an answer that arrives after this one was left is dropped.
const openedCanvasId = props.canvasId

async function rereadCells() {
  if (loadedId !== openedCanvasId) {
    rereadOwed = true
    return
  }
  const reply = await api.call('get', '/api/canvas/{canvas_id}', { path: { canvas_id: openedCanvasId } })
  if (loadedId !== openedCanvasId || props.canvasId !== openedCanvasId) return
  store.applyAgentCells(reply.cells)
}

async function loadCanvas() {
  const mine = ++generation
  const id = props.canvasId
  loadedId = null
  loadError.value = false
  try {
    const reply = await api.call('get', '/api/canvas/{canvas_id}', { path: { canvas_id: id } })
    if (mine !== generation) return
    store.setCanvas(toDocument(reply, id))
    loadedId = id
    if (rereadOwed) {
      rereadOwed = false
      reread()
    }
  } catch (err) {
    if (mine !== generation) return
    logger.error('Failed to load canvas', err)
    loadError.value = true
  }
}

function triggerRetrySave() {
  autoSave.retry()
}

onMounted(loadCanvas)

const agentCellCount = computed(() =>
  store.cells.filter(c => c.owner === 'agent' && c.streamState === 'complete').length
)

function onKeydown(e: KeyboardEvent) {
  const meta = e.metaKey || e.ctrlKey
  const focused = store.focusedCellId

  if (meta && !e.shiftKey && e.key === 'z') {
    e.preventDefault()
    store.undo()
    return
  }
  if (meta && e.shiftKey && e.key === 'Z') {
    e.preventDefault()
    store.redo()
    return
  }
  if (meta && e.shiftKey && e.key === 'E') {
    e.preventDefault()
    // Export is triggered via toolbar emit; this shortcut fires the palette's export button
    return
  }
  if (meta && e.key === 'l') {
    e.preventDefault()
    emit('focus-chat')
    return
  }
  if (focused) {
    const cell = store.cells.find(c => c.id === focused)
    if (cell?.owner === 'agent' && cell.streamState === 'complete') {
      if (e.altKey && e.key === 'Enter') {
        e.preventDefault()
        cell.owner = 'user'
        return
      }
      if (e.key === 'Escape') {
        e.preventDefault()
        store.deleteCell(focused)
        return
      }
    }
    if (meta && e.key === 'ArrowUp') {
      e.preventDefault()
      store.moveCell(focused, 'up')
      return
    }
    if (meta && e.key === 'ArrowDown') {
      e.preventDefault()
      store.moveCell(focused, 'down')
      return
    }
  }
}
</script>
