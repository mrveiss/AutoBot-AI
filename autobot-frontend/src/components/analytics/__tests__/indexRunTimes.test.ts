// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #20491: the sections filled by an index run say when that run completed, and nothing they do not know. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, ref } from 'vue'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { indexRunTime, noteIndexRunTime } from '@/composables/analytics/resultTimes'
import { useAnalyticsDataFetchers } from '@/composables/analytics/useAnalyticsDataFetchers'
import { useDeclarationPages } from '@/composables/analytics/useDeclarationPages'
import ProblemsReportSection from '../ProblemsReportSection.vue'
import DeclarationsSection from '../DeclarationsSection.vue'
import HardcodesSection from '../HardcodesSection.vue'
import CodeSmellsSection from '../CodeSmellsSection.vue'
import CodebaseChartsSection from '../panels/CodebaseChartsSection.vue'

const fetchWithAuth = vi.fn()
const apiCall = vi.fn()
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: (...a: unknown[]) => fetchWithAuth(...a) }))
vi.mock('@/utils/ApiClient', () => ({ default: { call: (...a: unknown[]) => apiCall(...a), get: vi.fn(), post: vi.fn() } }))
vi.mock('@/config/AppConfig.js', () => ({
  default: { getServiceUrl: async () => 'http://backend', getApiUrl: async () => 'http://backend/api' },
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

const AT = '2026-11-14T10:30:00+00:00'
const run = (status: string, last = AT) => ({ run: { run_id: 'r', status, last_completed_at: last } })
const NOT_KNOWN: [string, unknown][] = [
  ['running', run('running')],
  ['failed', run('failed')],
  ['never completed', run('failed', '')],
  ['without a run record', { run: null }],
]
const completed = <T extends object>(rows: T) => noteIndexRunTime(rows, run('completed'))

const chartProps = (codebaseStats: object | null, chartData: object | null) => ({
  codebaseStats, chartData, chartDataLoading: false, chartDataError: '', unifiedReportLoading: false,
  unifiedReportError: '', selectedCategory: 'all', availableCategories: [], analyzing: false,
})

function declarationPages(note: <T extends object>(rows: T) => T) {
  const pages = useDeclarationPages(() => '')
  pages.totals.value = note({ total: 0, functions: 0, classes: 0, variables: 0 })
  return pages
}

/** Each section with the props that hold its rows, the rows passed through `note`. */
const SECTIONS = [
  ['problems', ProblemsReportSection, (note) => ({ problems: note([]) }), 1],
  ['declarations', DeclarationsSection, (note) => ({ pages: declarationPages(note) }), 1],
  ['hardcodes', HardcodesSection, (note) => ({ hardcodes: note([]) }), 1],
  ['code smells', CodeSmellsSection, (note) => ({ smells: note([]), codeHealthScore: null }), 1],
  ['charts', CodebaseChartsSection, (note) => chartProps(note({}), note({})), 2],
] as [string, object, (note: <T extends object>(rows: T) => T) => Record<string, unknown>, number][]

const mountIt = (section: object, props: Record<string, unknown>) =>
  mount(section as typeof HardcodesSection, {
    props: props as never,
    global: { plugins: [i18n], stubs: { Icon: true, ProblemTypesChart: true, SeverityBarChart: true, RaceConditionsDonut: true, TopFilesChart: true } },
  })

const times = (w: ReturnType<typeof mountIt>) => w.findAll('[data-testid="result-time"]').map((t) => t.text())

describe.each(SECTIONS)('%s header', (_name, section, propsOf, headers) => {
  it('says when the completed run made the rows', () => {
    const shown = times(mountIt(section, propsOf(completed)))

    expect(shown).toHaveLength(headers)
    for (const text of shown) expect(text).toContain('2026')
  })

  it.each(NOT_KNOWN)('says no time for a run %s', (_case, body) => {
    expect(times(mountIt(section, propsOf((rows) => noteIndexRunTime(rows, body))))).toEqual([])
  })

  it("keeps none of the old source's time for other rows", async () => {
    const w = mountIt(section, propsOf(completed))

    await w.setProps(propsOf((rows) => rows) as never)

    expect(times(w)).toEqual([])
  })
})

describe('code smells header beside other rows', () => {
  const SMELL = { severity: 'high', description: 'long', file_path: 'a.py', smell_type: 'long_function' }
  const mountSmells = (props: Record<string, unknown>) =>
    mountIt(CodeSmellsSection, { smells: completed([SMELL]), codeHealthScore: null, ...props })

  it('puts the time on the index rows, not on the header, while a run of its own is listed', () => {
    const w = mountSmells({ latestRun: true })

    expect(times(w)).toEqual([])
    expect(w.get('[data-testid="smells-index-time"]').text()).toContain('2026')
    expect(w.get('[data-testid="smells-latest-run"]').text()).not.toContain('2026')
  })

  it('says no time while the rows are another category\'s', () => {
    const w = mountSmells({ stale: true })

    expect(times(w)).toEqual([])
    expect(w.find('[data-testid="smells-index-time"]').exists()).toBe(false)
  })
})

describe('the loaders keep the time of the answer with its rows', () => {
  const body = (status: string) => ({
    status: 'success', ...run(status), problems: [{ type: 'long_function', severity: 'low', file_path: 'a.py' }],
    hardcodes: [], stats: { total_files: 1 }, chart_data: { summary: {} },
  })
  const respond = (answer: unknown) => ({ ok: true, status: 200, json: async () => answer, text: async () => '' })
  const fetchers = () =>
    useAnalyticsDataFetchers({
      rootPath: ref('/repo'),
      sourceIdParam: computed(() => 'source_id=s1'),
      sourceIdQuery: computed(() => ({ source_id: 's1' })),
      withSourceId: (url: string) => `${url}?source_id=s1`,
      analyzing: ref(false),
      t: (key: string) => key,
      showToast: () => undefined,
      notify: () => undefined,
    })

  beforeEach(() => {
    fetchWithAuth.mockReset()
    apiCall.mockReset()
  })

  it.each([['completed', AT], ['running', undefined]])('after a %s run', async (status, expected) => {
    fetchWithAuth.mockImplementation(async () => respond(body(status)))
    apiCall.mockResolvedValue({ status: 'success', declarations: [], total_count: 0, ...run(status) })
    const f = fetchers()

    await Promise.all([
      f.getProblemsReport(), f.getCodebaseStats(), f.loadHardcodes(), f.loadChartData(), f.loadSmellProblems(),
      f.loadDeclarations(),
    ])

    const rows = [
      f.problemsReport.value, f.codebaseStats.value, f.hardcodeAnalysis.value, f.chartData.value,
      f.smellsForPanel.value, f.declarationPages.totals.value,
    ]
    expect(rows.map(indexRunTime)).toEqual(rows.map(() => expected))
  })
})
