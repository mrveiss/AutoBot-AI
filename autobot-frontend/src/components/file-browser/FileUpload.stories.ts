// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta, StoryObj } from '@storybook/vue3';
import FileUpload from './FileUpload.vue';
import { createLogger } from '@/utils/debugUtils';

const logger = createLogger('FileUploadStory');

const meta = {
  title: 'Components/FileBrowser/FileUpload',
  component: FileUpload,
  tags: ['autodocs'],
  argTypes: {
    onFilesSelected: { action: 'files-selected' },
  },
} as Meta<typeof FileUpload>;

export default meta;
// #7273: relaxed to StoryObj<Record<string, unknown>> for render-only stories that don't match component props
type Story = StoryObj<Record<string, unknown>>;

export const AroundAList: Story = {
  render: () => ({
    components: { FileUpload },
    template: `
      <FileUpload @files-selected="onFilesSelected">
        <p style="padding: 48px 16px; text-align: center;">Drag a file from the desktop over this list.</p>
      </FileUpload>
    `,
    methods: {
      onFilesSelected(files: File[]) {
        logger.info('Files selected:', files.map(f => f.name));
      },
    },
  }),
};
