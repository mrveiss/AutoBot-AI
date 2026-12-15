<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->

<script setup lang="ts">
/**
 * #23171: the changelog section of the release the code source is at, shown on the Code Sync page.
 *
 * The notes are markdown written by the release workflow. They are rendered as plain text (Vue
 * escapes the interpolation), never through v-html, so a changelog line cannot inject markup.
 * Nothing is shown when the source is not at a release: there are no notes to show.
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

const props = defineProps<{
  releaseVersion?: string | null
  releaseNotes?: string | null
}>()

const { t } = useI18n()

const heading = computed(() =>
  props.releaseVersion
    ? t('releaseNotesPanel.titleWithVersion', { version: props.releaseVersion })
    : t('releaseNotesPanel.title'),
)
</script>

<template>
  <section v-if="releaseNotes" class="card p-5 mb-6" data-test="release-notes">
    <h2 class="text-lg font-semibold text-autobot-text-primary mb-2">{{ heading }}</h2>
    <pre
      class="text-sm text-autobot-text-secondary whitespace-pre-wrap break-words max-h-96 overflow-y-auto"
      data-test="release-notes-body"
    >{{ releaseNotes }}</pre>
  </section>
</template>
