// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta, StoryObj } from '@storybook/vue3';
import AuditChainCard from './AuditChainCard.vue';
import { chainReport, chainStatus, failedReport } from './__tests__/auditChainReport';

const meta = {
  title: 'Components/Audit/AuditChainCard',
  component: AuditChainCard,
  tags: ['autodocs'],
  argTypes: {
    onVerify: { action: 'verify' },
    onRetry: { action: 'retry' },
    'onShow-entry': { action: 'show-entry' },
  },
} as Meta<typeof AuditChainCard>;

export default meta;
// #7273: relaxed to StoryObj<Record<string, unknown>>, as in the sibling stories
type Story = StoryObj<Record<string, unknown>>;

export const Verified: Story = { args: { status: chainStatus() } };

export const Failed: Story = { args: { status: chainStatus(failedReport()) } };

export const NoResult: Story = { args: { status: chainStatus(null) } };

export const Running: Story = { args: { status: chainStatus(), verifying: true } };

export const NothingToCheckYet: Story = {
  args: {
    status: {
      last_result: chainReport({ chain_started: false, tail_check: 'not_started', rows_checked: 0, head_seq: 0 }),
      head_seq: 0,
    },
  },
};

export const EndNotCompared: Story = { args: { status: chainStatus(chainReport({ tail_check: 'unavailable' })) } };

export const NewEntriesVerified: Story = { args: { status: chainStatus(chainReport({ from_seq: 900, rows_checked: 301 })) } };

export const FewerEntriesThanAtTheLastCheck: Story = { args: { status: { ...chainStatus(), head_seq: 1100 } } };

export const UnreachableAfterAFailedCheck: Story = {
  args: { status: chainStatus(failedReport()), unreachable: true },
};

export const OnlyOneProcessHasAResult: Story = {
  args: { status: chainStatus(chainReport({ this_process_only: true })) },
};

export const Loading: Story = { args: { status: null, loading: true } };

export const Unreachable: Story = { args: { status: null, unreachable: true } };

export const CheckRefused: Story = {
  args: { status: chainStatus(), verifyErrorKey: 'audit.chain.errors.alreadyRunning' },
};
