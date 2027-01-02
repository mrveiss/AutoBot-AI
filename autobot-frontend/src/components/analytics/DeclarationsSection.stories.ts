// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta } from '@storybook/vue3';
import type { StoryObj } from '@storybook/vue3';
import DeclarationsSection from './DeclarationsSection.vue';
import { DECLARATION_TYPES, useDeclarationPages } from '@/composables/analytics/useDeclarationPages';

const sampleDeclarations = [
  {
    name: 'get_redis_client',
    file_path: 'autobot-backend/utils/redis.py',
    line_number: 12,
    is_exported: true,
    declaration_type: 'function',
  },
  {
    name: 'ChatController',
    file_path: 'autobot-frontend/src/controllers/ChatController.ts',
    line_number: 5,
    is_exported: true,
    declaration_type: 'class',
  },
  {
    name: 'API_BASE_URL',
    file_path: 'autobot-frontend/src/config/ssot-config.ts',
    line_number: 3,
    is_exported: true,
    declaration_type: 'variable',
  },
  {
    name: 'MessageType',
    file_path: 'autobot-backend/schemas/common.py',
    line_number: 22,
    is_exported: false,
    declaration_type: 'type',
  },
];

// A filled pages object: the story has no source, so nothing is requested.
function pagesOf(rows: typeof sampleDeclarations) {
  const pages = useDeclarationPages(() => '');
  const of = (type: string) =>
    rows.filter((row) => row.declaration_type === type).map((row) => ({ ...row, type }));
  for (const type of DECLARATION_TYPES) {
    Object.assign(pages.groups[type], { rows: of(type), loaded: true });
  }
  pages.totals.value = {
    total: DECLARATION_TYPES.reduce((sum, type) => sum + of(type).length, 0),
    functions: of('function').length,
    classes: of('class').length,
    variables: of('variable').length,
  };
  return pages;
}

const meta = {
  title: 'Components/Analytics/DeclarationsSection',
  component: DeclarationsSection,
  tags: ['autodocs'],
  argTypes: {
    pages: { control: false },
    loading: { control: 'boolean' },
  },
} as Meta<typeof DeclarationsSection>;

export default meta;
// #7273: relaxed to StoryObj<Record<string, unknown>> for render-only stories that don't match component props
type Story = StoryObj<Record<string, unknown>>;

export const Default: Story = {
  args: {
    pages: pagesOf(sampleDeclarations),
    loading: false,
  },
};

export const Loading: Story = {
  args: {
    pages: pagesOf([]),
    loading: true,
  },
};

export const Empty: Story = {
  args: {
    pages: pagesOf([]),
    loading: false,
  },
};

export const LargeDataset: Story = {
  args: {
    pages: pagesOf(
      Array.from({ length: 50 }, (_, i) => ({
        name: `function_${i}`,
        file_path: `module_${i % 5}/file.py`,
        line_number: (i + 1) * 10,
        is_exported: i % 3 === 0,
        declaration_type: DECLARATION_TYPES[i % 3],
      })),
    ),
    loading: false,
  },
};
