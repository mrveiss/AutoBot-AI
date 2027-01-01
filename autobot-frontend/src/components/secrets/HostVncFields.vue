<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  The VNC part of a saved infrastructure host (#24495): the raw VNC (RFB) port the Desktop controls connect to,
  the web (noVNC) port the viewer loads, and the host's VNC password. An empty web port means the configured
  desktop web port.
-->
<template>
  <div class="grid grid-cols-1 gap-4 md:grid-cols-2">
    <BaseInput
      type="number"
      data-testid="host-vnc-port"
      required
      :min="PORT_MIN"
      :max="PORT_MAX"
      :label="t('security.secretsManager.vncPort')"
      :helper-text="t('security.secretsManager.vncPortHint')"
      :error="portError(vncPort)"
      :model-value="String(vncPort ?? '')"
      @update:model-value="emit('update:vncPort', toPort($event))"
    />
    <BaseInput
      type="number"
      data-testid="host-web-port"
      :min="PORT_MIN"
      :max="PORT_MAX"
      :label="t('security.secretsManager.vncWebPort')"
      :placeholder="String(defaultWebPort)"
      :helper-text="t('security.secretsManager.vncWebPortHint', { port: defaultWebPort })"
      :error="portError(webPort)"
      :model-value="String(webPort ?? '')"
      @update:model-value="emit('update:webPort', toPort($event))"
    />
    <BaseInput
      type="password"
      autocomplete="new-password"
      :label="t('security.secretsManager.vncPassword')"
      :placeholder="t('security.secretsManager.vncPasswordPlaceholder')"
      :model-value="password"
      @update:model-value="emit('update:password', $event)"
    />
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { BaseInput } from '@autobot/ui'
import { getConfig } from '@/config/ssot-config'
import { isPortNumber, PORT_MAX, PORT_MIN } from '@/config/vnc-client'

defineProps<{ vncPort: number | null; webPort: number | null; password: string }>()
const emit = defineEmits<{
  'update:vncPort': [value: number | null]
  'update:webPort': [value: number | null]
  'update:password': [value: string]
}>()
const { t } = useI18n()

const defaultWebPort = getConfig().vnc.desktop.port

const toPort = (text: string): number | null => (text === '' ? null : Number(text))

/** Nothing to say about an empty field: a missing raw port is the form's "required". */
const portError = (value: number | null): string | undefined =>
  value === null || isPortNumber(value)
    ? undefined
    : t('security.secretsManager.portOutOfRange', { min: PORT_MIN, max: PORT_MAX })
</script>
