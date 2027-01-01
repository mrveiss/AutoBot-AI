// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * What one live event on `workflow:{id}` changes in a listed workflow (#17643, #17477).
 *
 * Two publishers, two shapes: `api/workflow.py` (`workflow_*`: `step_id`, `step_index`, for an approval request
 * `context.step_index`) and `services/approval_gate_service.py` (`approval_*`: `workflow_step`, `status`).
 */
import { ownValue } from '@autobot/ui';
import type { ActiveWorkflow, WorkflowStepStatus } from '@/composables/useWorkflowBuilder';

const STATUS_AFTER: Record<string, WorkflowStepStatus> = {
  workflow_step_completed: 'completed',
  workflow_approval_required: 'waiting_approval',
  approval_pending: 'waiting_approval',
};

/** The 0-based index of the step the event is about, when the event or the entry tells. */
function stepIndexOf(workflow: ActiveWorkflow, payload: Record<string, unknown>): number | undefined {
  if (payload.event_type === 'approval_pending') {
    const found = workflow.steps.findIndex((s) => s.step_id === payload.workflow_step);
    return found < 0 ? undefined : found;
  }
  const context = payload.context as { step_index?: unknown } | undefined;
  const index = payload.step_index ?? context?.step_index;
  return typeof index === 'number' ? index : undefined;
}

/**
 * Patch `workflow` from an event.
 *
 * @returns false when the event does not carry the new state, so the workflow has to be read again: an approval
 * that was decided, withdrawn or expired, or a pending one for a step the entry does not hold.
 */
export function patchWorkflowFromEvent(workflow: ActiveWorkflow, payload: Record<string, unknown>): boolean {
  const type = String(payload.event_type);
  if (type.startsWith('approval_') && type !== 'approval_pending') return false;

  // The publishers count steps from 0; current_step counts from 1, like the status API. Converted here only (#21171).
  const index = stepIndexOf(workflow, payload);
  if (index !== undefined) workflow.current_step = index + 1;
  if (typeof payload.total_steps === 'number') workflow.total_steps = payload.total_steps;

  const stepId = payload.step_id ?? payload.workflow_step;
  const step = workflow.steps.find((s) => s.step_id === stepId);
  if (!step) return type !== 'approval_pending';
  if (type === 'workflow_approval') step.status = payload.approved ? 'approved' : 'skipped';
  else step.status = ownValue(STATUS_AFTER, type, 'executing');
  return true;
}
