// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta, StoryObj } from '@storybook/vue3'
import { ref } from 'vue'
import SchedulePicker from './SchedulePicker.vue'
import type { ScheduleSpec, ScheduleTranslate } from '../schedule/types'

// The kit owns keys, never strings: the story shows each key's last part, with its values.
const translate: ScheduleTranslate = (key, params) =>
  [key.split('.').pop(), ...Object.values(params ?? {})].join(' ')

const meta = {
  title: 'Kit/SchedulePicker',
  component: SchedulePicker,
  args: { modelValue: null, translate, locale: 'en', defaultTimezone: 'UTC' },
  argTypes: { locale: { control: 'text' }, defaultTimezone: { control: 'text' } },
  render: (args) => ({
    components: { SchedulePicker },
    setup: () => ({ args, spec: ref<ScheduleSpec | null>(args.modelValue) }),
    template: '<SchedulePicker v-bind="args" v-model="spec" />',
  }),
} satisfies Meta<typeof SchedulePicker>

export default meta
type Story = StoryObj<typeof meta>

export const NewSchedule: Story = {}
export const SavedCron: Story = { args: { modelValue: { kind: 'cron', timezone: 'UTC', cron: '0 2 * * *' } } }
export const CompanyTime: Story = {
  args: { modelValue: { kind: 'cron', timezone: 'Europe/Riga', cron: '30 9 * * 1' }, companyTimezone: 'Europe/Riga' },
}
/** A saved expression the picker cannot read. */
export const UnreadableExpression: Story = { args: { modelValue: { kind: 'cron', timezone: 'UTC', cron: 'not a cron' } } }
