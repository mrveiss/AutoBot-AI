<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  UiModeToggle — the Minimal / Full switch in the header (#18240). A toggle
  button, not a menu: aria-pressed is true while Minimal is on, focus stays on
  the button after a press, and the change is announced through the kit's one
  live region. The mode itself lives in useUiMode (the only writer of data-ui).
-->
<template>
  <BaseTooltip :text="$t('nav.uiMode.tip')" placement="bottom">
    <template #default="{ describedby }">
      <BaseButton
        ref="buttonRef"
        variant="ghost"
        class="h-10"
        :aria-label="$t('nav.uiMode.label')"
        :aria-pressed="isMinimal"
        :aria-describedby="describedby"
        data-testid="ui-mode-toggle"
        @click="onToggle"
      >
        <template #icon-left>
          <Icon name="layout" />
        </template>
        <span class="hidden xl:inline">{{ $t('nav.uiMode.label') }}</span>
      </BaseButton>
    </template>
  </BaseTooltip>
</template>

<script setup lang="ts">
import { computed, ref, type ComponentPublicInstance } from 'vue'
import { BaseButton, BaseTooltip } from '@autobot/ui'
import { useUiMode, useUiModeAnnouncer } from '@/composables/useUiMode'
import Icon from '@/components/ui/Icon.vue'

const { uiMode, toggle } = useUiMode()
const announceMode = useUiModeAnnouncer()
const buttonRef = ref<ComponentPublicInstance | null>(null)
const isMinimal = computed(() => uiMode.value === 'minimal')

function onToggle(): void {
  toggle()
  announceMode(uiMode.value)
}

defineExpose({ focus: () => (buttonRef.value?.$el as HTMLElement | undefined)?.focus() })
</script>
