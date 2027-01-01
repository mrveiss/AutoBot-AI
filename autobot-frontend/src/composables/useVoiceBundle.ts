// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * useVoiceBundle.ts — composable for per-user voice toolset bundle (GH#7422).
 *
 * User-facing: GET /api/voice/realtime/bundle/me → resolved bundle + tool list.
 * Admin-facing: PUT /api/admin/voice/bundle/{userId} → assign bundle to user.
 */

import { ref } from 'vue'
import type { InjectionKey, Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useVoiceBundle')

export type VoiceBundleName = 'voice_safe' | 'voice_extended' | 'voice_admin'

/** One entry of GET /api/voice/bundles; `tool_count` is what the caller would get. */
export interface VoiceBundleOption {
  name: VoiceBundleName
  label: string
  description: string
  tool_count: number
}

export interface UserBundleInfo {
  bundle_name: VoiceBundleName
  tool_count: number
  resolution: 'user_override' | 'role_default' | 'global_env'
}

export interface UserBundleAssignment {
  user_id: string
  bundle_name: VoiceBundleName | null
}

export interface VoiceBundleInjectedState {
  bundleInfo: Ref<UserBundleInfo | null>
  loading: Ref<boolean>
  error: Ref<string | null>
}

export const VOICE_BUNDLE_STATE_KEY: InjectionKey<VoiceBundleInjectedState> =
  Symbol('VoiceBundleInfo.state')

/** The bundle's translated name; the server's label, then the name, for one with no translation. */
export function useVoiceBundleLabel() {
  const { t, te } = useI18n()
  return (name: string, serverLabel?: string): string => {
    const key = `voiceBundle.names.${name}`
    return te(key) ? t(key) : (serverLabel ?? name)
  }
}

export function useVoiceBundle() {
  const bundleInfo = ref<UserBundleInfo | null>(null)
  const loading = ref(false)
  const error = ref<string | null>(null)

  async function fetchMyBundle(): Promise<void> {
    loading.value = true
    error.value = null
    try {
      const res = await apiClient.rawRequest(`/api/voice/realtime/bundle/me`)
      if (!res.ok) {
        const body = await res.json().catch(() => ({}))
        throw HttpError.withDetail(res.status, res.statusText, (body as { detail?: string }).detail)
      }
      bundleInfo.value = (await res.json()) as UserBundleInfo
    } catch (err) {
      logger.error('Failed to fetch voice bundle info:', err)
      error.value = err instanceof Error ? err.message : 'Failed to load voice bundle'
      bundleInfo.value = null
    } finally {
      loading.value = false
    }
  }

  return { bundleInfo, loading, error, fetchMyBundle }
}

export function useAdminVoiceBundle() {
  const saving = ref(false)
  const saveError = ref<string | null>(null)

  async function assignBundle(
    userId: string,
    bundleName: VoiceBundleName | null,
  ): Promise<boolean> {
    saving.value = true
    saveError.value = null
    try {
      const res = await apiClient.rawRequest(`/api/admin/voice/bundle/${userId}`, {
        method: 'PUT',
        body: { bundle_name: bundleName },
      })
      if (!res.ok) {
        const body = await res.json().catch(() => ({}))
        throw HttpError.withDetail(res.status, res.statusText, (body as { detail?: string }).detail)
      }
      return true
    } catch (err) {
      logger.error('Failed to assign voice bundle:', err)
      saveError.value = err instanceof Error ? err.message : 'Failed to assign bundle'
      return false
    } finally {
      saving.value = false
    }
  }

  async function getUserBundle(userId: string): Promise<UserBundleAssignment | null> {
    try {
      const res = await apiClient.rawRequest(`/api/admin/voice/bundle/${userId}`)
      if (!res.ok) return null
      return (await res.json()) as UserBundleAssignment
    } catch {
      return null
    }
  }

  async function listBundles(): Promise<VoiceBundleOption[] | null> {
    try {
      const res = await apiClient.rawRequest(`/api/voice/bundles`)
      if (!res.ok) return null
      return (await res.json()) as VoiceBundleOption[]
    } catch (err) {
      logger.error('Failed to list voice bundles:', err)
      return null
    }
  }

  return { saving, saveError, assignBundle, getUserBundle, listBundles }
}
