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

type Status<W> = { success: boolean; data?: { workflow: W } | null };
type Step = { status: string; step_id?: string; description?: string };
interface Listed { workflow_id: string; name?: string; steps?: Step[] }

/** Toasts for waits elsewhere after one reconnect: an administrator's list holds every user's workflows. */
const MAX_ANNOUNCED_AT_ONCE = 3;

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

  /**
   * Shows a waiting workflow once per mount, so a later reload never re-displays a cleared one. Only a display uses
   * that up: a list without a waiting workflow, or a status that cannot be read, may come from a backend process
   * that does not hold it. False when the status read failed (a superseded reply still carries its data).
   */
  async function restoreWaitingWorkflow(): Promise<boolean> {
    if (restoreAttempted) return true;
    const waiting = activeWorkflows.value.find(waits);
    if (!currentWorkflow.value && !waiting) return true;
    restoreAttempted = true;
    if (currentWorkflow.value || !waiting) return true;
    const issued = generation;
    const response = await fetchStatus(waiting.workflow_id);
    if (!response.data) {
      restoreAttempted = false;
      return false;
    }
    const stillWanted = response.success && issued === generation && !currentWorkflow.value;
    if (stillWanted) currentWorkflow.value = response.data.workflow;
    return true;
  }

  /**
   * The displayed workflow again, and the restore armed for the list read that follows. False when the read failed.
   * A 404 keeps the display: another backend process may hold the workflow, and one that is really gone cannot be
   * told apart until #19806 gives the workflows a shared home.
   */
  async function rereadShown(): Promise<boolean> {
    restoreAttempted = false;
    const shown = currentWorkflow.value?.workflow_id;
    if (!shown) return true;
    let response: Status<W> | undefined;
    await refreshIfDisplayed(currentWorkflow, shown, async (id) => (response = await fetchStatus(id)));
    return !!response?.data;
  }

  /** Steps announced by `rereadAll` so far: each is said once per mount, however often the socket drops. */
  const announced = new Set<string>();

  /** The waits of workflows that are not displayed, each named with its workflow. */
  function announceWaiting(announce: (notice: Record<string, unknown>) => void): void {
    const displayed = currentWorkflow.value?.workflow_id;
    let left = MAX_ANNOUNCED_AT_ONCE;
    for (const wf of activeWorkflows.value.filter((w) => w.workflow_id !== displayed)) {
      for (const step of wf.steps?.filter((s) => s.status === 'waiting_approval') ?? []) {
        const key = `${wf.workflow_id}/${step.step_id}`;
        if (announced.has(key)) continue;
        if (left-- <= 0) return;
        announced.add(key);
        const description = [wf.name, step.description || step.step_id].filter(Boolean).join(': ');
        announce({ type: 'step_confirmation_required', step_id: step.step_id, step_data: { description } });
      }
    }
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
    announceWaiting(announce);
    return shown && loaded.every(Boolean);
  }

  return { readStatus, refreshAfterAnswer, restoreWaitingWorkflow, rereadAll, invalidate };
}
