// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Select and start handlers for the Workflow Builder runner (#21043).
 *
 * A failed start or a failed select is reported through the notification bus, never silent, and a
 * second Start while one is in flight is ignored. The calls themselves stay in `useWorkflowBuilder`;
 * this only decides what the user is told.
 */
import { reactive, watch, type Ref } from 'vue';
import type { ActiveWorkflow } from '@/composables/useWorkflowBuilder';

type Toast = (message: string, type: 'success' | 'error' | 'warning' | 'info') => unknown;

/** What a start came to, read from the started workflow itself, whatever is selected by then. */
export type StartOutcome = 'confirmed' | 'unconfirmed' | 'failed';

export interface RunnerSelectionDeps {
  t: (key: string) => string;
  showToast: Toast;
  navigateToRunner: () => void;
  activeWorkflows: Ref<ActiveWorkflow[]>;
  currentWorkflow: Ref<ActiveWorkflow | null>;
  executingWorkflow: Ref<boolean>;
  startWorkflow: (workflowId: string) => Promise<StartOutcome>;
  getWorkflowStatus: (workflowId: string) => Promise<ActiveWorkflow | null>;
  /**
   * False while the selected company and the one whose lists are on screen disagree (#21520): a Start
   * would carry the NEW company's X-Organization-Id for a workflow loaded under the OLD one. The caller
   * tells the user; this only refuses. Omitted = always agrees.
   */
  companyAgrees?: () => boolean;
  /** Reload the workflow lists (the builder's refresh-all). */
  reload?: () => Promise<unknown>;
  /** Reload only the active list (the runner's own Refresh). */
  reloadActive?: () => Promise<unknown>;
}

export function useRunnerSelection(deps: RunnerSelectionDeps) {
  let selectSeq = 0;
  let committed: ActiveWorkflow | null = null;
  let inFlight = 0;
  // Starts the server accepted. A stale or unread status must not offer Start for one of these again.
  const acceptedStarts = reactive(new Set<string>());
  // A newer snapshot of the `committed` workflow (started, re-read) replaces it while it is still on screen:
  // a superseded lookup may write another workflow over it, and restores `committed` after that.
  watch(deps.currentWorkflow, (shown) => {
    if (shown && shown.workflow_id === committed?.workflow_id) committed = shown;
  }, { flush: 'sync' });

  function selectionFailed(): false {
    deps.showToast(deps.t('workflow.builder.selectFailed'), 'error');
    return false;
  }

  /** Fetch the server status; a rejected lookup counts as a failed one. */
  async function fetchStatus(workflowId: string): Promise<ActiveWorkflow | null> {
    inFlight++;
    try {
      return await deps.getWorkflowStatus(workflowId);
    } catch {
      return null;
    } finally {
      inFlight--;
    }
  }

  /**
   * Make *workflowId* the runner's current workflow. A listed entry is shown at once, then the
   * server status replaces it (a listed not-started entry can be stale); the entry stays only when
   * the fetch fails. A lookup that finishes after a newer select never overwrites it.
   */
  async function selectWorkflow(workflowId: string): Promise<boolean> {
    const mine = ++selectSeq;
    if (inFlight === 0) committed = deps.currentWorkflow.value;
    const local = deps.activeWorkflows.value.find((wf) => wf.workflow_id === workflowId);
    if (local) deps.currentWorkflow.value = committed = local;
    const fetched = await fetchStatus(workflowId);
    if (mine !== selectSeq) {
      // The same workflow already on screen is as new or newer (it may have been started since).
      if (deps.currentWorkflow.value?.workflow_id !== committed?.workflow_id) deps.currentWorkflow.value = committed;
      return false;
    }
    if (!fetched) return selectionFailed();
    committed = fetched;
    return true;
  }

  /** Open the runner on *workflowId* (the runner shows first, the load follows, #1367). */
  async function handleViewWorkflow(workflowId: string): Promise<boolean> {
    deps.navigateToRunner();
    return selectWorkflow(workflowId);
  }

  /**
   * Start *workflowId* and tell the user once, by what came of it; *startedMessage* is the confirmed start's
   * text. Null: nothing was sent (a start in flight or already accepted, or the company is still switching).
   */
  async function handleStartWorkflow(workflowId: string, startedMessage?: string): Promise<StartOutcome | null> {
    if (deps.executingWorkflow.value || acceptedStarts.has(workflowId)) return null;
    if (deps.companyAgrees && !deps.companyAgrees()) return null;
    let outcome: StartOutcome;
    try {
      outcome = await deps.startWorkflow(workflowId);
    } catch {
      // No answer to the start itself: it is not known to have failed.
      deps.showToast(deps.t('workflow.builder.startUnconfirmed'), 'warning');
      return 'unconfirmed';
    }
    if (outcome === 'failed') {
      deps.showToast(deps.t('workflow.builder.startFailed'), 'error');
      return outcome;
    }
    acceptedStarts.add(workflowId);
    if (outcome === 'confirmed') deps.showToast(startedMessage ?? deps.t('workflow.builder.started'), 'success');
    else deps.showToast(deps.t('workflow.builder.startUnconfirmed'), 'warning');
    return outcome;
  }

  /** The runner's Refresh: the selected workflow, which is a separate ref, then the active list. */
  async function handleRefresh(): Promise<void> {
    const before = deps.currentWorkflow.value;
    const selection = selectSeq;
    if (before) {
      // Not through `fetchStatus`: a refresh is not a select, and must not hold back `committed`.
      const status = await deps.getWorkflowStatus(before.workflow_id).catch(() => null);
      // A superseded read also answers null. It is no failure: a newer one, or another selection, owns the view.
      if (!status && selection === selectSeq && deps.currentWorkflow.value === before) {
        deps.showToast(deps.t('workflow.builder.refreshFailed'), 'warning');
      }
    }
    // After the read: the list reload forgets a workflow that left the list, which would supersede it.
    await deps.reloadActive?.();
  }

  /**
   * A version was restored (#20711): reload the lists, and re-read the workflow when the runner has it
   * selected, since the lists and `currentWorkflow` are separate refs. `readStatus` keeps another
   * workflow the user selected during the read.
   */
  async function handleRestored(payload: { workflowId: string }): Promise<void> {
    const reloading = deps.reload?.();
    if (deps.currentWorkflow.value?.workflow_id === payload.workflowId) {
      // A failed read is not "nothing to show": the restore stands, so say only the refresh failed.
      const status = await fetchStatus(payload.workflowId);
      if (!status) deps.showToast(deps.t('workflow.builder.restoreRefreshFailed'), 'warning');
    }
    // refreshAll resolves false when a list failed to load; the old definition may still be listed.
    if ((await reloading) === false) deps.showToast(deps.t('workflow.builder.restoreListsStale'), 'warning');
  }

  return { selectWorkflow, handleViewWorkflow, handleStartWorkflow, handleRefresh, handleRestored, acceptedStarts };
}
