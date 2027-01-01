// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook, so a request it makes fails.
import type { Meta, StoryObj } from '@storybook/vue3'
import ReposTab from './ReposTab.vue'
import type { SkillRepo } from '@/composables/useSkills'

const REPO: SkillRepo = {
  id: 'repo-1',
  name: 'Team skills',
  url: 'skills/team',
  repo_type: 'local',
  skill_count: 12,
  status: 'active',
  last_synced: null,
}

const meta = {
  title: 'Skills/ReposTab',
  component: ReposTab,
  args: { repos: [REPO] },
} satisfies Meta<typeof ReposTab>

export default meta
type Story = StoryObj<typeof meta>

export const Listed: Story = {}
export const Empty: Story = { args: { repos: [] } }
export const LongText: Story = { args: { repos: [{ ...REPO, name: 'A long repository name '.repeat(6) }] } }
