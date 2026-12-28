// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The dashboards Grafana has for AutoBot, as Grafana itself lists them (#22158).
 *
 * The console used to keep its own list. It named 8 of the 15 provisioned dashboards by ids Grafana
 * does not know, so every "Open in Grafana" link was a 404. A dashboard added to or renamed in the
 * provisioning set now shows here without a change to the console.
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { createLogger, httpErrorFrom } from '@autobot/ui'
import { getGrafanaUrl } from '@/config/ssot-config'
import { GRAFANA_DASHBOARD_TAG, GRAFANA_FIRST_DASHBOARD_UID, GRAFANA_TIMEOUT_MS } from '@/constants/monitoring'
import { useLatestLoad } from '@/composables/useLatestLoad'

const logger = createLogger('GrafanaDashboards')

export interface GrafanaDashboardInfo {
  uid: string
  title: string
  /** What the dashboard is about; the tag all of them share is left out. */
  tags: string[]
}

/** A dashboard's address in Grafana, embedded or in its own tab. Both take the uid Grafana gave. */
export function grafanaDashboardUrl(uid: string, params?: Record<string, string>): string {
  const address = `${getGrafanaUrl()}/d/${encodeURIComponent(uid)}`
  return params ? `${address}?${new URLSearchParams(params)}` : address
}

/** One search result as a dashboard; null when it has no uid to open it by. */
function toDashboard(item: unknown): GrafanaDashboardInfo | null {
  const found = item as { uid?: unknown; title?: unknown; tags?: unknown } | null
  if (typeof found?.uid !== 'string' || !found.uid) return null
  const tags = Array.isArray(found.tags) ? found.tags.map(String) : []
  return {
    uid: found.uid,
    title: typeof found.title === 'string' && found.title ? found.title : found.uid,
    tags: tags.filter((tag) => tag !== GRAFANA_DASHBOARD_TAG),
  }
}

async function readDashboards(): Promise<GrafanaDashboardInfo[]> {
  const query = new URLSearchParams({ type: 'dash-db', tag: GRAFANA_DASHBOARD_TAG })
  // Grafana is a separate service behind the console's own nginx: no SLM bearer token applies, so
  // neither canonical client can address it.
  // eslint-disable-next-line no-restricted-syntax
  const response = await fetch(`${getGrafanaUrl()}/api/search?${query}`, {
    signal: AbortSignal.timeout(GRAFANA_TIMEOUT_MS),
  })
  if (!response.ok) throw await httpErrorFrom(response)
  const found: unknown = await response.json()
  // A sign-in page or an error object is not an empty list.
  if (!Array.isArray(found)) throw new TypeError(`Grafana search: ${typeof found}`)
  return found.map(toDashboard).filter((dashboard) => dashboard !== null)
}

export function useGrafanaDashboards() {
  const { t } = useI18n()
  const { loading, error, load: loadLatest } = useLatestLoad()
  const dashboards = ref<GrafanaDashboardInfo[]>([])
  const selectedUid = ref(GRAFANA_FIRST_DASHBOARD_UID)

  const selected = computed<GrafanaDashboardInfo | null>(
    () => dashboards.value.find((dashboard) => dashboard.uid === selectedUid.value) ?? dashboards.value[0] ?? null,
  )

  function load(): Promise<void> {
    return loadLatest(
      readDashboards,
      (found) => { dashboards.value = found },
      (err) => {
        logger.warn('Grafana did not list its dashboards:', err)
        return t('monitoring.grafanaDashboards.unreadableBody')
      },
    )
  }

  return { dashboards, selected, selectedUid, loading, error, load }
}
