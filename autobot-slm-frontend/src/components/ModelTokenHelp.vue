<script setup lang="ts">
// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Where the setup wizard's model token comes from: the licence to accept, then the token to create (#23921). */
import { MODEL_TOKENS_URL, VOICE_MODEL_LICENCE_LINK } from '@/constants/modelLinks'
</script>

<template>
  <p class="model-token-help">
    {{ $t('setupWizardView.requiredForTTSVoice') }}
    <a :href="VOICE_MODEL_LICENCE_LINK" target="_blank" rel="noopener">{{ $t('setupWizardView.acceptLicense') }}</a>{{ $t('setupWizardView.then') }}<a :href="MODEL_TOKENS_URL" target="_blank" rel="noopener">{{ $t('setupWizardView.createAToken') }}</a>.
  </p>
</template>

<style scoped>
.model-token-help {
  color: var(--text-secondary);
  font-size: var(--text-sm);
  margin-bottom: var(--spacing-3);
}

.model-token-help a {
  color: var(--color-accent);
}
</style>
