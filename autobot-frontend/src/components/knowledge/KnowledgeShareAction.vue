<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  KnowledgeShareAction — the Share button of one knowledge entry (#18906). It shows only for the
  entry's owner (the server's `can_share`) or an administrator, the two the share routes admit.
  An id with no stored fact behind it (a search hit can be one) shows nothing.
-->
<template>
  <BaseAlert v-if="accessError" variant="error">{{ accessError }}</BaseAlert>
  <BaseButton v-if="canShare" variant="outline" data-testid="share-entry" @click="open = true">
    <Icon name="share-alt" aria-hidden="true" />{{ $t('common.share') }}
  </BaseButton>
  <ShareKnowledgeDialog v-if="open" is-open :fact-id="factId" :fact-title="factTitle" @close="open = false" />
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { BaseAlert, BaseButton, isHttpError } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { useKnowledgeCollaboration } from '@/composables/useKnowledgeCollaboration'
import { useUserStore } from '@/stores/useUserStore'
import { createLogger } from '@/utils/debugUtils'
import ShareKnowledgeDialog from './ShareKnowledgeDialog.vue'

const props = defineProps<{ factId: string; factTitle: string }>()

const logger = createLogger('KnowledgeShareAction')
const userStore = useUserStore()
const { getAccessInfo, error } = useKnowledgeCollaboration()
/** The server's `can_share`; null until the entry is known to be readable. */
const ownerMayShare = ref<boolean | null>(null)
const canShare = computed(() => ownerMayShare.value !== null && (ownerMayShare.value || userStore.isAdmin))
const open = ref(false)
const accessError = ref<string | null>(null)

watch(
  () => props.factId,
  async (factId) => {
    ownerMayShare.value = null
    open.value = false
    accessError.value = null
    try {
      const access = await getAccessInfo(factId)
      // A late answer for the entry shown before must not decide this one.
      if (factId === props.factId) ownerMayShare.value = access.can_share
    } catch (err) {
      logger.warn('Access information could not be read: %o', err)
      const noSuchFact = isHttpError(err) && err.status === 404
      if (factId === props.factId && !noSuchFact) accessError.value = error.value
    }
  },
  { immediate: true },
)
</script>
