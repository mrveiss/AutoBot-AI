<script lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss
import { ownValue, type SemanticVariant } from '@autobot/ui'

const ROLE_VARIANTS: Record<string, SemanticVariant> = {
  manager: 'primary',
  coordinator: 'info',
  specialist: 'success',
  worker: 'neutral',
}

/** Badge colour for an org_role; an unknown role reads as neutral. */
export function roleVariant(role: string): SemanticVariant {
  return ownValue(ROLE_VARIANTS, role, 'neutral')
}

/** The translated role, or the raw value when the backend sends a role we have no text for. */
export function roleText(t: (key: string) => string, te: (key: string) => boolean, role: string): string {
  return te(`orgRoles.${role}`) ? t(`orgRoles.${role}`) : role
}
</script>

<script setup lang="ts">
/**
 * Org tree row content (#1780, #14780)
 *
 * The role badge, name and report count of one agent. Nesting, selection, ARIA and the keyboard
 * come from the kit BaseTree, which renders this in its `node` slot.
 */
import { BaseBadge } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import type { AgentOrgNode } from '@/composables/useAutobotApi'

defineProps<{ node: AgentOrgNode }>()

const { t, te } = useI18n()
</script>

<template>
  <span class="flex items-center gap-2 w-full">
    <BaseBadge :variant="roleVariant(node.org_role)" size="xs" :rounded="false">
      {{ roleText(t, te, node.org_role) }}
    </BaseBadge>
    <span class="font-medium">{{ node.name }}</span>
    <span v-if="node.direct_reports_count" class="ml-auto text-xs">{{
      $t('agents.orgTreeNode.value0Reports', { value0: node.direct_reports_count })
    }}</span>
  </span>
</template>
