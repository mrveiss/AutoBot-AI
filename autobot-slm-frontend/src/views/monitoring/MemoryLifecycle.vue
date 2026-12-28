<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  MemoryLifecycle -- SLM > Monitoring > Memory, admin only (#12632). What each node's knowledge memory
  keeps in use, what it lets go cold and which facts qualify for deletion. Read only; read when the
  page opens and on Refresh, because each read goes through the facts of a node.
-->
<template>
  <div class="flex flex-col gap-4 p-4 text-(--aui-color-text)" data-testid="slm-memory">
    <header class="flex flex-wrap items-baseline gap-3">
      <h2 class="m-0 text-xl font-semibold">{{ t(`${NS}.title`) }}</h2>
      <p class="m-0 text-(--aui-color-text-muted)">{{ t(`${NS}.subtitle`) }}</p>
      <BaseButton variant="secondary" size="sm" class="ms-auto" :loading="loading" data-testid="slm-memory-refresh" @click="read">
        {{ t(`${NS}.refresh`) }}
      </BaseButton>
    </header>

    <p v-if="loading && nodes.length === 0" role="status" class="m-0 flex items-center gap-2 text-(--aui-color-text-muted)" data-testid="slm-memory-loading">
      <BaseSpinner size="sm" />{{ t(`${NS}.loading`) }}
    </p>
    <BaseAlert v-else-if="error" variant="error" data-testid="slm-memory-error" :title="t(`${NS}.errorTitle`)" :message="error" />
    <MemoryLifecycleNode v-for="node in error ? [] : nodes" :key="node.node" :node="node" />
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseSpinner } from '@autobot/ui'
import MemoryLifecycleNode from '@/components/monitoring/memory/MemoryLifecycleNode.vue'
import { autobotApiErrorMessage } from '@/composables/autobotApiError'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { useMemoryLifecycleApi, type NodeMemoryLifecycle } from '@/composables/useMemoryLifecycleApi'

const NS = 'monitoring.memoryLifecycle'
const { t } = useI18n()
const api = useMemoryLifecycleApi()
const { loading, error, load } = useLatestLoad()
const nodes = ref<NodeMemoryLifecycle[]>([])

function read(): Promise<void> {
  return load(
    api.getLifecycle,
    (answer) => { nodes.value = answer.nodes },
    (err) => {
      nodes.value = []
      return autobotApiErrorMessage(err, t(`${NS}.errorBody`))
    },
  )
}

onMounted(read)
</script>
