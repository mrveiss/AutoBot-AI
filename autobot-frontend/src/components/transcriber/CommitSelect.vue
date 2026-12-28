<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { ref } from 'vue'

/**
 * A select whose choice is an action. A choice with the pointer is reported at once. Arrow and letter keys on a
 * closed select change it step by step on some systems, so a choice by keyboard is reported by Enter or on leaving.
 * It keeps showing the saved value until the parent passes the new one.
 */
const props = defineProps<{ value: string }>()
const emit = defineEmits<{ (e: 'commit', value: string): void }>()

const box = ref<HTMLSelectElement | null>(null)
const pending = ref<string | null>(null)
let byKeyboard = false

function reset() {
  pending.value = null
  if (box.value) box.value.value = props.value
}

function commit() {
  const chosen = pending.value
  reset()
  if (chosen !== null && chosen !== props.value) emit('commit', chosen)
}

function onChange() {
  pending.value = box.value?.value ?? null
  if (!byKeyboard) commit()
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Enter') commit()
  else if (event.key === 'Escape') reset()
  else byKeyboard = true
}

function onBlur() {
  commit()
  byKeyboard = false
}
</script>

<template>
  <select
    ref="box"
    :value="pending ?? value"
    @change="onChange"
    @keydown="onKeydown"
    @pointerdown="byKeyboard = false"
    @blur="onBlur"
  >
    <slot />
  </select>
</template>
