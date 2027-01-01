// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * User-facing notices for the workflow socket's waits and refusals (#17677).
 *
 * `step_confirmation_required` is a wait: the executor parks the step in
 * `waiting_approval` and resumes only on `approve_step`. This module never
 * answers it -- it points at the step, and the persistent StepApprovalCard
 * (rendered from the step's server status) is where the answer is given.
 */
import { ownValue } from '@autobot/ui';
import { useNotificationBus } from '@/composables/useNotificationBus';
import i18n from '@/i18n';
import type { Ref } from 'vue';

export const WORKFLOW_NOTICE_TYPES = [
  'step_confirmation_required',
  'step_rejected_by_judge',
  'automation_control_refused',
] as const;

export type WorkflowNoticeType = (typeof WORKFLOW_NOTICE_TYPES)[number];

const text = (value: unknown): string => (typeof value === 'string' ? value : '');

/** The backend's degradation codes (`judges/__init__.py`, `DEGRADATION_*`), each with its sentence (#24512). */
export const JUDGE_DEGRADATION_KEYS = {
  judge_unavailable: 'workflow.builder.judgeUnavailable',
  evaluation_error: 'workflow.builder.judgeEvaluationError',
} as const;

export function useWorkflowSocketNotices() {
  const { showToast } = useNotificationBus();
  const t = (key: string, params?: Record<string, string>): string =>
    i18n.global.t(key, params ?? {}) as string;

  /** A refusal with a `reason_code` has its own sentence, and neither the code nor its reason is shown. */
  function judgeRefusal(code: string, reason: string): string {
    const known = code || (ownValue(JUDGE_DEGRADATION_KEYS, reason, '') && reason); // an older server's `reason`
    if (known) return t(ownValue(JUDGE_DEGRADATION_KEYS, known, 'workflow.builder.judgeRefusedUnknown'));
    if (!reason) return t('workflow.builder.judgeRefusedUnknown');
    return t('workflow.builder.stepRejectedByJudge', { reason });
  }

  /** Why a step was refused before it ran: a step it needs did not complete, or the judge's answer. */
  function refusal(data: Record<string, unknown>): string {
    const code = text(data.reason_code);
    if (code !== 'prerequisite_not_completed') return judgeRefusal(code, text(data.reason));
    const missing = Array.isArray(data.missing_steps) ? data.missing_steps.map(String).join(', ') : '';
    return t('workflow.builder.stepPrerequisiteNotCompleted', { step: text(data.step_name), missing });
  }

  /** Show the notice for one socket message; returns its workflow id. */
  function showWorkflowNotice(data: Record<string, unknown>): string {
    const step = (data.step_data ?? {}) as Record<string, unknown>;
    if (data.type === 'step_confirmation_required') {
      const label = text(step.description) || text(data.step_id);
      showToast(t('workflow.builder.stepAwaitingApproval', { step: label }), 'warning');
    } else if (data.type === 'step_rejected_by_judge') {
      showToast(refusal(data), 'error');
    } else {
      showToast(t('workflow.builder.controlRefused'), 'error');
    }
    return text(data.workflow_id);
  }

  return { showWorkflowNotice };
}

interface Displayed {
  workflow_id: string;
}

/**
 * Refresh the displayed workflow from a notice, only while it is still the one
 * the notice names -- checked on arrival and again on the response, so a notice
 * for another workflow, or a reply after a switch, never replaces it. A failed
 * response leaves the display unchanged.
 */
export async function refreshIfDisplayed<W extends Displayed>(
  displayed: Ref<W | null>,
  workflowId: string,
  fetchStatus: (id: string) => Promise<{ success: boolean; data?: { workflow: W } | null }>,
): Promise<void> {
  if (displayed.value?.workflow_id !== workflowId) return;
  const response = await fetchStatus(workflowId);
  if (!response.success || !response.data) return;
  if (displayed.value?.workflow_id !== workflowId) return;
  displayed.value = response.data.workflow;
}
