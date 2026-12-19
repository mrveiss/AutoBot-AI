// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect } from 'vitest'
import FlagChangeHistory from '../FlagChangeHistory.vue'
import { renderComponent } from '@/test/utils/test-utils'
import type { EnforcementMode } from '@/types/featureFlags'

interface HistoryEntry {
  timestamp: string
  mode: EnforcementMode
  changed_by: string
}

describe('FlagChangeHistory', () => {
  const mockHistory: HistoryEntry[] = [
    {
      timestamp: new Date(Date.now() - 3600000).toISOString(),
      mode: 'enforced',
      changed_by: 'admin@example.com',
    },
    {
      timestamp: new Date(Date.now() - 86400000).toISOString(),
      mode: 'log_only',
      changed_by: 'moderator@example.com',
    },
    {
      timestamp: new Date(Date.now() - 604800000).toISOString(),
      mode: 'disabled',
      changed_by: 'developer@example.com',
    },
  ]

  function renderHistory(props = {}) {
    return renderComponent(FlagChangeHistory, {
      props: {
        history: [],
        loading: false,
        ...props,
      },
    })
  }

  describe('Rendering', () => {
    it('renders the component layout', () => {
      renderHistory()
      const container = document.querySelector('.flag-change-history')
      expect(container).not.toBeNull()
    })

    it('renders section header with icon and title', () => {
      renderHistory()
      const header = document.querySelector('.section-header')
      expect(header).not.toBeNull()

      const icon = header?.querySelector('.icon')
      expect(icon).not.toBeNull()
    })
  })

  describe('Empty State', () => {
    it('shows empty state when history is empty', () => {
      renderHistory({ history: [] })
      const emptyState = document.querySelector('.empty-state')
      expect(emptyState).not.toBeNull()
    })

    it('shows empty state icon', () => {
      renderHistory({ history: [] })
      const icon = document.querySelector('.empty-icon .icon')
      expect(icon).not.toBeNull()
    })
  })

  describe('Loading State', () => {
    it('shows loading state when loading is true and no history', () => {
      renderHistory({ loading: true, history: [] })
      const loadingState = document.querySelector('.loading-state')
      expect(loadingState).not.toBeNull()
    })

    it('hides loading state when history is present', () => {
      renderHistory({ loading: true, history: mockHistory })
      const loadingState = document.querySelector('.loading-state')
      expect(loadingState).toBeNull()
    })
  })

  describe('Timeline Display', () => {
    it('renders the kit timeline as a named ordered list when history is present', () => {
      renderHistory({ history: mockHistory })
      const timeline = document.querySelector('ol.aui-timeline')
      expect(timeline).not.toBeNull()
      expect(timeline?.getAttribute('aria-label')).toBeTruthy()
    })

    it('renders correct number of timeline entries', () => {
      renderHistory({ history: mockHistory })
      const entries = document.querySelectorAll('.aui-timeline__item')
      expect(entries.length).toBe(mockHistory.length)
    })

    it('tints each entry by its mode', () => {
      renderHistory({ history: mockHistory })
      const entries = document.querySelectorAll('.aui-timeline__item')

      expect(entries[0]).toHaveClass('aui-timeline__item--success')
      expect(entries[1]).toHaveClass('aui-timeline__item--warning')
      expect(entries[2]).toHaveClass('aui-timeline__item--neutral')
    })

    it('renders a marker with an icon for each entry', () => {
      renderHistory({ history: mockHistory })
      const markers = document.querySelectorAll('.aui-timeline__marker .icon')

      expect(markers.length).toBe(mockHistory.length)
    })

    it('renders a mode badge for each entry', () => {
      renderHistory({ history: mockHistory })
      const badges = document.querySelectorAll('.aui-timeline__title .aui-badge')

      expect(badges.length).toBe(mockHistory.length)
    })
  })

  describe('Entry Details', () => {
    it('renders changed_by information in each entry', () => {
      renderHistory({ history: mockHistory })
      const body = document.querySelectorAll('.aui-timeline__body')

      expect(body.length).toBe(mockHistory.length)
      expect(body[0]).toHaveTextContent('admin@example.com')
      expect(body[1]).toHaveTextContent('moderator@example.com')
      expect(body[2]).toHaveTextContent('developer@example.com')
    })

    it('shows system author when changed_by is empty', () => {
      const historyWithoutAuthor: HistoryEntry[] = [
        {
          timestamp: new Date().toISOString(),
          mode: 'enforced',
          changed_by: '',
        },
      ]

      renderHistory({ history: historyWithoutAuthor })
      const body = document.querySelector('.aui-timeline__body')
      expect(body?.textContent).toContain('system')
    })
  })

  describe('Legend', () => {
    it('shows legend when history is present', () => {
      renderHistory({ history: mockHistory })
      const legend = document.querySelector('.legend')
      expect(legend).not.toBeNull()
    })

    it('hides legend when history is empty', () => {
      renderHistory({ history: [] })
      const legend = document.querySelector('.legend')
      expect(legend).toBeNull()
    })

    it('renders one badge per mode in the legend', () => {
      renderHistory({ history: mockHistory })
      expect(document.querySelectorAll('.legend .aui-badge').length).toBe(3)
    })
  })

  describe('Timestamp Formatting', () => {
    it('renders formatted timestamps for each entry', () => {
      renderHistory({ history: mockHistory })
      const timestamps = document.querySelectorAll('.aui-timeline__time')

      expect(timestamps.length).toBe(mockHistory.length)
      timestamps.forEach((ts) => {
        expect(ts.textContent).toBeTruthy()
        // Should contain date/time elements
        expect(ts.textContent).toMatch(/\d+/)
      })
    })
  })
})
