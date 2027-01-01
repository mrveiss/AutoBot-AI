// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Status refreshes for the Workflow Builder that must not replace the wrong workflow (#21033).
 *
 * - `refreshAfterAnswer`: the re-read after a step answer. It goes through `refreshIfDisplayed`, so a
 *   slow reply for workflow A never replaces the displayed workflow B. The request still runs for a
 *   workflow that is not displayed, because it is what releases that step's answer lock.
 * - `readStatus`: an explicit read that displays its result, unless another workflow was selected while it
 *   was in flight (#21306).
 * - `restoreWaitingWorkflow`: after a reload with no `workflow` query nothing is displayed, so no
 *   approval card renders. The first active workflow (list order) with a `waiting_approval` step is
 *   displayed, but only while nothing has been displayed by the time its status arrives.
 * - `rereadAll`: after the notice socket was down (#24512). A company switch (`invalidate`) ends it.
 */
import type { Ref } from 'vue';
import { refreshIfDisplayed } from '@/composables/useWorkflowSocketNotices';

type Status<W> = { success: boolean; httpStatus?: number; data?: { workflow: W } | null };
interface Listed { workflow_id: string; steps?: Array<{ status: string; step_id?: string; description?: string }> }

export interface StatusRefreshDeps<W extends Listed> {
  currentWorkflow: Ref<W | null>;
  activeWorkflows: Ref<W[]>;
  /** One status request, through the answer-lock bookkeeping. */
  fetchStatus: (workflowId: string) => Promise<Status<W>>;
}

export function useWorkflowStatusRefresh<W extends Listed>(deps: StatusRefreshDeps<W>) {
  const { currentWorkflow, activeWorkflows, fetchStatus } = deps;

  /** Resolves true when the status was read (the refresh succeeded), whether or not it was displayed. */
  async function refreshAfterAnswer(workflowId: string): Promise<boolean> {
    let read = false;
    const tracked = async (id: string) => {
      const response = await fetchStatus(id);
      read = response.success && !!response.data;
      return response;
    };
    if (currentWorkflow.value?.workflow_id === workflowId) await refreshIfDisplayed(currentWorkflow, workflowId, tracked);
    else await tracked(workflowId);
    return read;
  }

  /**
   * Read one workflow's status and display it; null when the read failed. The read is returned either way, but
   * it is displayed only while the display is as it was when the read started, or already shows this workflow:
   * a slow read for A must not replace a workflow B selected meanwhile (#21306).
   */
  async function readStatus(workflowId: string): Promise<W | null> {
    const shownBefore = currentWorkflow.value?.workflow_id;
    const response = await fetchStatus(workflowId);
    if (!response.success || !response.data) return null;
    const shownNow = currentWorkflow.value?.workflow_id;
    if (shownNow === shownBefore || shownNow === workflowId) currentWorkflow.value = response.data.workflow;
    return response.data.workflow;
  }

  let restoreAttempted = false;
  let generation = 0;
  const waits = (wf: W): boolean => !!wf.steps?.some((s) => s.status === 'waiting_approval');

  /** A company switch: a status still on its way belongs to the previous company. */
  function invalidate(): void {
    generation++;
  }

  /** One-shot per mount: only the initial load restores, so a later reload never re-displays a cleared workflow.
   * False when the status read failed (a superseded reply still carries its data). */
  async function restoreWaitingWorkflow(): Promise<boolean> {
    if (restoreAttempted) return true;
    restoreAttempted = true;
    if (currentWorkflow.value) return true;
    const waiting = activeWorkflows.value.find(waits);
    if (!waiting) return true;
    const issued = generation;
    const response = await fetchStatus(waiting.workflow_id);
    if (response.success && response.data && issued === generation && !currentWorkflow.value) {
      currentWorkflow.value = response.data.workflow;
    }
    return !!response.data;
  }

  /**
   * The displayed workflow again; one the server no longer has (404) leaves the screen. Arms the restore, so the
   * list read that follows shows a waiting workflow when nothing is displayed. False when the read failed.
   */
  async function rereadShown(): Promise<boolean> {
    restoreAttempted = false;
    const shown = currentWorkflow.value?.workflow_id;
    if (!shown) return true;
    let response: Status<W> | undefined;
    await refreshIfDisplayed(currentWorkflow, shown, async (id) => (response = await fetchStatus(id)));
    if (response?.httpStatus !== 404) return !!response?.data;
    if (currentWorkflow.value?.workflow_id === shown) currentWorkflow.value = null;
    return true;
  }

  /**
   * After the notice socket was down (#24512): the displayed workflow, then the lists. A wait in a workflow that
   * is not displayed is announced, since its notice may be the one that was lost. False when a read failed.
   */
  async function rereadAll(
    loadLists: () => Promise<boolean[]>,
    announce: (notice: Record<string, unknown>) => void,
  ): Promise<boolean> {
    const issued = generation;
    const shown = await rereadShown();
    if (issued !== generation) return true; // the company switch reloads everything itself
    const loaded = await loadLists();
    if (issued !== generation) return true;
    const displayed = currentWorkflow.value?.workflow_id;
    const other = activeWorkflows.value.find((wf) => wf.workflow_id !== displayed && waits(wf));
    const step = other?.steps?.find((s) => s.status === 'waiting_approval');
    if (step) announce({ type: 'step_confirmation_required', step_id: step.step_id, step_data: step });
    return shown && loaded.every(Boolean);
  }

  return { readStatus, refreshAfterAnswer, restoreWaitingWorkflow, rereadAll, invalidate };
}
