// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect, vi, afterEach } from 'vitest'
import FlagChangeHistory from '../FlagChangeHistory.vue'
import { renderComponent } from '@/test/utils/test-utils'
import { ICONS } from '@/components/ui/Icon.vue'
import type { EnforcementMode } from '@/types/featureFlags'

interface HistoryEntry {
  timestamp: string
  mode: EnforcementMode
  changed_by: string
}

const K = 'featureFlags.changeHistory.'

describe('FlagChangeHistory', () => {
  afterEach(() => vi.useRealTimers())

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

    it('draws the marker icon that belongs to each mode', () => {
      renderHistory({ history: mockHistory })
      const paths = Array.from(document.querySelectorAll('.aui-timeline__marker path')).map((p) => p.getAttribute('d'))

      expect(paths).toEqual([ICONS['shield-alt'], ICONS['clipboard-list'], ICONS.ban])
    })

    it('shows a badge per entry with the mode variant and mode label', () => {
      renderHistory({ history: mockHistory })
      const badges = document.querySelectorAll('.aui-timeline__title .aui-badge')

      expect(badges.length).toBe(mockHistory.length)
      expect(badges[0]).toHaveClass('aui-badge--success')
      expect(badges[0].textContent?.trim()).toBe(`${K}modeEnforced`)
      expect(badges[1]).toHaveClass('aui-badge--warning')
      expect(badges[1].textContent?.trim()).toBe(`${K}modeLogOnly`)
      expect(badges[2]).toHaveClass('aui-badge--neutral')
      expect(badges[2].textContent?.trim()).toBe(`${K}modeDisabled`)
    })

    it('describes the change per mode in the entry body', () => {
      renderHistory({ history: mockHistory })
      const body = document.querySelectorAll('.aui-timeline__body')

      expect(body[0].querySelector('p')?.textContent).toBe(`${K}actionEnforced`)
      expect(body[1].querySelector('p')?.textContent).toBe(`${K}actionLogOnly`)
      expect(body[2].querySelector('p')?.textContent).toBe(`${K}actionDisabled`)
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

    it('renders the exact relative time of each change in the body', () => {
      vi.useFakeTimers({ toFake: ['Date'] })
      vi.setSystemTime(new Date('2026-01-15T12:00:00Z'))
      renderHistory({
        history: [
          { timestamp: '2026-01-15T11:00:00Z', mode: 'enforced', changed_by: 'a' },
          { timestamp: '2026-01-08T12:00:00Z', mode: 'disabled', changed_by: 'b' },
        ],
      })
      const body = document.querySelectorAll('.aui-timeline__body')

      expect(body[0].textContent).toMatch(/1 hour ago/)
      expect(body[1].textContent).toMatch(/7 days ago/)
    })

    it('says just now (the justNow key) for a change made this instant', () => {
      vi.useFakeTimers({ toFake: ['Date'] })
      vi.setSystemTime(new Date('2026-01-15T12:00:00Z'))
      renderHistory({ history: [{ timestamp: '2026-01-15T12:00:00Z', mode: 'enforced', changed_by: 'a' }] })
      expect(document.querySelector('.aui-timeline__body')?.textContent).toContain(`${K}justNow`)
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
      expect(body?.textContent).toContain(`${K}system`)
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

    it('renders one badge per mode in the legend, in mode order, with the mode variant', () => {
      renderHistory({ history: mockHistory })
      const badges = document.querySelectorAll('.legend .aui-badge')

      expect(badges.length).toBe(3)
      expect(badges[0]).toHaveClass('aui-badge--neutral')
      expect(badges[0].textContent?.trim()).toBe(`${K}modeDisabled`)
      expect(badges[1]).toHaveClass('aui-badge--warning')
      expect(badges[1].textContent?.trim()).toBe(`${K}modeLogOnly`)
      expect(badges[2]).toHaveClass('aui-badge--success')
      expect(badges[2].textContent?.trim()).toBe(`${K}modeEnforced`)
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
