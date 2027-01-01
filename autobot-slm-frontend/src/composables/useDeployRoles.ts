// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The roles a new deployment can be given (#21629).
 *
 * Carries over what the unmounted DeploymentWizard did for DeploymentsView: a role list
 * that cannot be read falls back to the built-in role metadata, and choosing a role
 * chooses the roles it depends on.
 */
import { computed, ref } from 'vue'
import { createLogger } from '@autobot/ui'
import { NODE_ROLE_METADATA } from '@/constants/node-roles'
import { useFleetStore } from '@/stores/fleet'
import type { RoleInfo } from '@/types/slm'

const logger = createLogger('useDeployRoles')

export type DeployRole = Pick<RoleInfo, 'name' | 'description' | 'category' | 'dependencies'>

function builtInRoles(): DeployRole[] {
  return Object.values(NODE_ROLE_METADATA).map(({ name, description, category }) => ({
    name,
    description,
    category,
    dependencies: [],
  }))
}

export function useDeployRoles() {
  const fleetStore = useFleetStore()
  const fallback = ref<DeployRole[]>([])

  const roles = computed<DeployRole[]>(() =>
    fleetStore.availableRoles?.length ? fleetStore.availableRoles : fallback.value
  )

  async function loadRoles(): Promise<void> {
    try {
      await fleetStore.fetchRoles()
    } catch (e) {
      logger.warn('Role list unavailable from the API; using the built-in role metadata:', e)
      fallback.value = builtInRoles()
    }
  }

  /** `selected` with `name` taken out, or put in together with the listed roles it depends on. */
  function toggled(selected: string[], name: string): string[] {
    if (selected.includes(name)) return selected.filter((role) => role !== name)
    const listed = new Set<string>(roles.value.map((role) => role.name))
    const needed = (roles.value.find((role) => role.name === name)?.dependencies ?? []).filter((dep) => listed.has(dep))
    return [...new Set([...selected, name, ...needed])]
  }

  return { roles, loadRoles, toggled }
}
