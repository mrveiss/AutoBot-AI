// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The roles a new deployment can be given (#21629).
 *
 * Carries over what the unmounted DeploymentWizard did for DeploymentsView: a role list
 * that cannot be read falls back to the built-in role metadata, and choosing a role
 * chooses the roles it depends on. A list kept from an earlier read is marked as old.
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

/** `from` and every name reached from it through `next`; the set ends a cycle. */
function withChain(from: string, next: (name: string) => string[]): Set<string> {
  const found = new Set([from])
  for (const name of found) next(name).forEach((other) => found.add(other))
  return found
}

export function useDeployRoles() {
  const fleetStore = useFleetStore()
  const fallback = ref<DeployRole[]>([])

  /** The last read failed and the list shown is the one from an earlier read. */
  const rolesMayBeOld = ref(false)

  const roles = computed<DeployRole[]>(() =>
    fleetStore.availableRoles?.length ? fleetStore.availableRoles : fallback.value
  )

  async function loadRoles(): Promise<void> {
    try {
      await fleetStore.fetchRoles()
      rolesMayBeOld.value = false
    } catch (e) {
      logger.warn('Role list unavailable from the API; using the built-in role metadata:', e)
      fallback.value = builtInRoles()
      rolesMayBeOld.value = !!fleetStore.availableRoles?.length
    }
  }

  /** The listed roles `name` depends on. */
  function needs(name: string): string[] {
    const listed = new Set<string>(roles.value.map((role) => role.name))
    return (roles.value.find((role) => role.name === name)?.dependencies ?? []).filter((dep) => listed.has(dep))
  }

  /** The listed roles that depend on `name`. */
  function neededBy(name: string): string[] {
    return roles.value.filter((role) => role.dependencies?.includes(name)).map((role) => role.name)
  }

  /**
   * `selected` with `name` put in together with everything it depends on, or taken out together
   * with everything that depends on it, each followed through the whole chain.
   */
  function toggled(selected: string[], name: string): string[] {
    if (!selected.includes(name)) return [...new Set([...selected, ...withChain(name, needs)])]
    const dropped = withChain(name, neededBy)
    return selected.filter((role) => !dropped.has(role))
  }

  return { roles, rolesMayBeOld, loadRoles, toggled }
}
