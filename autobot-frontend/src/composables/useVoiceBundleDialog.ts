// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * useVoiceBundleDialog.ts — the voice bundle column and assign dialog of the user list (#20976).
 */

import { ref } from 'vue'
import { useAdminVoiceBundle } from '@/composables/useVoiceBundle'
import type { VoiceBundleName, VoiceBundleOption } from '@/composables/useVoiceBundle'

interface BundleUser {
  id: string
  username: string
}

export function useVoiceBundleDialog() {
  const {
    saving: bundleSaving,
    saveError: bundleError,
    assignBundle,
    getUserBundle,
    listBundles,
  } = useAdminVoiceBundle()
  const userBundles = ref<Record<string, VoiceBundleName | null | undefined>>({})
  const bundleTarget = ref<BundleUser | null>(null)
  const newBundleName = ref<VoiceBundleName | null>(null)
  // The dialog's choices come from the server; an empty list is asked for again on the next open.
  const bundleOptions = ref<VoiceBundleOption[]>([])
  const bundleListFailed = ref(false)
  // Stale-result guard: unique symbol per openBundleModal call — survives same-user reopen.
  // A string userId guard fails when the modal is closed and reopened for the same user:
  // both opens share the same id, so the stale first fetch passes the guard and overwrites
  // newBundleName with its result (coercing null to string or vice versa).
  const bundleModalFetchToken = ref<symbol | null>(null)
  const bundleModalLoading = ref(false)

  async function loadBundleOptions(): Promise<void> {
    if (bundleOptions.value.length > 0) return
    bundleListFailed.value = false
    const options = await listBundles()
    bundleOptions.value = options ?? []
    bundleListFailed.value = options === null
  }

  function loadUserBundles(userList: BundleUser[]): void {
    const toFetch = userList.filter(u => userBundles.value[u.id] === undefined)
    if (toFetch.length === 0) return
    Promise.all(
      toFetch.map(user =>
        getUserBundle(user.id)
          .then(assignment => { userBundles.value[user.id] = assignment?.bundle_name ?? null })
          .catch(() => { userBundles.value[user.id] = null })
      )
    )
  }

  function openBundleModal(user: BundleUser): void {
    bundleTarget.value = user
    void loadBundleOptions()
    const cached = userBundles.value[user.id]
    if (cached !== undefined) {
      newBundleName.value = cached
      bundleModalFetchToken.value = null
      return
    }
    // Cache miss: loadUserBundles fetch is still in flight. Issue a targeted fetch so
    // the modal shows the real current value rather than defaulting to null.
    newBundleName.value = null
    bundleModalLoading.value = true
    const token = Symbol()
    bundleModalFetchToken.value = token
    getUserBundle(user.id)
      .then(assignment => {
        if (bundleModalFetchToken.value !== token) return
        const bundleName = assignment?.bundle_name ?? null
        userBundles.value[user.id] = bundleName
        newBundleName.value = bundleName
      })
      .catch(() => {
        if (bundleModalFetchToken.value !== token) return
        userBundles.value[user.id] = null
        newBundleName.value = null
      })
      .finally(() => {
        if (bundleModalFetchToken.value === token) bundleModalLoading.value = false
      })
  }

  function closeBundleModal(): void {
    bundleModalFetchToken.value = null
    bundleModalLoading.value = false
    bundleTarget.value = null
  }

  async function doAssignBundle(): Promise<void> {
    if (!bundleTarget.value) return
    const userId = bundleTarget.value.id
    const ok = await assignBundle(userId, newBundleName.value)
    if (ok) {
      userBundles.value[userId] = newBundleName.value
      closeBundleModal()
    }
  }

  return {
    userBundles,
    bundleTarget,
    newBundleName,
    bundleModalLoading,
    bundleOptions,
    bundleListFailed,
    bundleSaving,
    bundleError,
    loadUserBundles,
    openBundleModal,
    closeBundleModal,
    doAssignBundle,
  }
}
