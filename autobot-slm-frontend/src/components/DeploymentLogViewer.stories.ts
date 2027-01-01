// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook.
import type { Meta, StoryObj } from '@storybook/vue3'
import DeploymentLogViewer from './DeploymentLogViewer.vue'

// The component reconnects every 3 s until its deployment has finished, so the story answers with a
// socket that reports a finished one and never closes by itself.
class FinishedDeploymentSocket {
  onopen: (() => void) | null = null
  onmessage: ((event: { data: string }) => void) | null = null

  constructor() {
    setTimeout(() => {
      this.onopen?.()
      this.send({ type: 'log', log_type: 'success', message: 'Deployment finished' })
      this.send({ type: 'status', status: 'completed', progress: 100 })
    }, 0)
  }

  private send(data: object): void {
    this.onmessage?.({ data: JSON.stringify(data) })
  }

  close(): void {}
}

const meta = {
  title: 'Deployments/DeploymentLogViewer',
  component: DeploymentLogViewer,
  args: { deploymentId: 'deployment-1', visible: true },
  beforeEach: () => {
    const real = window.WebSocket
    window.WebSocket = FinishedDeploymentSocket as unknown as typeof WebSocket
    return () => {
      window.WebSocket = real
    }
  },
} satisfies Meta<typeof DeploymentLogViewer>

export default meta
type Story = StoryObj<typeof meta>

export const Finished: Story = {}
