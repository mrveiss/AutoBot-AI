<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025-2026 mrveiss
// Author: mrveiss

/**
 * CodeSourceCard - the configured code source (node, repo, branch, last commit) with
 * configure/edit and remove actions (Issue #779), split out of CodeSyncView.
 */

import { computed } from 'vue'
import type { NodeCodeSource } from '@/composables/useCodeSource'
import { getCommitHashDisplay, getCommitUrl } from '@/utils/commitHashUtils'

const props = defineProps<{ codeSource: NodeCodeSource | null }>()
defineEmits<{ configure: []; remove: [] }>()

// Formatted commit hash with full hash for tooltip (Issue #866)
const codeSourceCommit = computed(() => getCommitHashDisplay(props.codeSource?.last_known_commit))
// An absent or blank commit has no hash to format; the helper's English fallback is replaced by the i18n label.
const hasCommit = computed(() => !!props.codeSource?.last_known_commit?.trim())
</script>

<template>
  <div class="card p-5 mb-6">
    <div class="flex items-center justify-between mb-4">
      <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('codeSyncView.codeSource') }}</h2>
      <button
        @click="$emit('configure')"
        class="btn btn-primary text-sm"
      >
        {{ codeSource ? $t('codeSyncView.edit') : $t('codeSyncView.configure') }}
      </button>
    </div>

    <div v-if="codeSource" class="flex items-center justify-between">
      <div>
        <p class="font-medium text-autobot-text-primary">{{ codeSource.hostname || codeSource.node_id }}</p>
        <p class="text-sm text-autobot-text-tertiary">{{ codeSource.repo_path }} ({{ codeSource.branch }})</p>
        <p class="text-sm text-autobot-text-tertiary">
          {{ $t('codeSyncView.lastCommit') }}
          <a
            v-if="getCommitUrl(codeSourceCommit.full)"
            :href="getCommitUrl(codeSourceCommit.full)!"
            target="_blank"
            rel="noopener noreferrer"
            class="font-mono text-autobot-primary hover:text-autobot-primary-dark hover:underline"
            :title="codeSourceCommit.full || $t('codeSyncView.viewCommitOnGithub')"
          >
            {{ hasCommit ? codeSourceCommit.display : $t('codeSyncView.unknownCommit') }}
          </a>
          <span
            v-else
            class="font-mono cursor-help"
            :title="codeSourceCommit.full || $t('codeSyncView.fullCommitHashUnavailable')"
          >
            {{ hasCommit ? codeSourceCommit.display : $t('codeSyncView.unknownCommit') }}
          </span>
        </p>
      </div>
      <button @click="$emit('remove')" class="btn btn-error text-sm">
        {{ $t('codeSyncView.remove') }}
      </button>
    </div>
    <div v-else class="text-autobot-text-tertiary">
      {{ $t('codeSyncView.noCodeSourceConfigured') }}
    </div>
  </div>
</template>
