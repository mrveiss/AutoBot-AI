<template>
  <div class="flex flex-col gap-3" data-testid="org-model-config">
    <div class="flex items-center justify-between">
      <h3>
        <Icon name="cog" />
        {{ $t('knowledge.orgModelConfig.title') }}
      </h3>
      <BaseButton variant="outline" size="sm" :disabled="busy" @click="load">
        {{ $t('knowledge.orgModelConfig.refresh') }}
      </BaseButton>
    </div>
    <p>{{ $t('knowledge.orgModelConfig.description') }}</p>
    <p v-if="!loaded && busy" data-testid="org-config-loading">{{ $t('common.loading') }}</p>
    <p v-if="loaded && !hasStored" data-testid="org-config-unset">
      {{ $t('knowledge.orgModelConfig.notSet') }}
    </p>

    <BaseAlert v-if="error" variant="error" :message="error" data-testid="org-config-error" />
    <BaseAlert
      v-if="saved"
      variant="success"
      :message="$t('knowledge.orgModelConfig.saved')"
      data-testid="org-config-saved"
    />

    <div class="flex flex-wrap items-end gap-3">
      <BaseInput
        v-for="field in FIELDS"
        :key="field"
        v-model="form[field]"
        :label="$t(`knowledge.orgModelConfig.fields.${field}`)"
        :placeholder="effectiveText(field)"
        size="sm"
        :disabled="busy"
      />
      <BaseButton variant="primary" size="sm" :disabled="busy" :loading="busy" @click="save">
        {{ $t('knowledge.orgModelConfig.save') }}
      </BaseButton>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted } from 'vue'
import Icon from '@/components/ui/Icon.vue'
import { BaseAlert, BaseButton, BaseInput } from '@autobot/ui'
import { useOrgModelConfig, type OrgModelForm } from '@/composables/knowledge/useOrgModelConfig'

const FIELDS: (keyof OrgModelForm)[] = ['llm_provider', 'llm_model', 'embedding_model']

const { form, busy, error, saved, hasStored, loaded, load, save, effectiveText } = useOrgModelConfig()

onMounted(load)
</script>
