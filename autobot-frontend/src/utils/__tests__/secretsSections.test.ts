// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #21909: the sections other packages add to the Secrets page.
import { describe, expect, it } from 'vitest'
import { DUPLICATES_VIEW, addSecretsSection, secretsSections, type SecretsSection } from '../secretsSections'

const section = (id: string): SecretsSection => ({
  id,
  labelKey: 'common.close',
  component: { render: () => null },
  props: () => ({}),
  tabQuery: () => ({}),
})

describe('secretsSections', () => {
  it('has none until a package adds one', () => {
    expect(secretsSections()).toEqual([])
    addSecretsSection(section('made-up'))
    expect(secretsSections().map(({ id }) => id)).toEqual(['made-up'])
  })

  it("refuses an id that is taken, the page's own included, and keeps the first section", () => {
    const [first] = secretsSections()
    expect(() => addSecretsSection(section('made-up'))).toThrow('already has a section "made-up"')
    expect(() => addSecretsSection(section(DUPLICATES_VIEW))).toThrow('already has a section "duplicates"')
    expect(secretsSections()).toEqual([first])
  })
})
