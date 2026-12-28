// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Select and start handlers for the Workflow Builder runner (#21043).
 *
 * A failed start or a failed select is reported through the notification bus, never silent, and a
 * second Start while one is in flight is ignored, as is one after a start that the server accepted. The
 * calls themselves stay in `useWorkflowBuilder`; this only decides what the user is told.
 */
import { ref, type Ref } from 'vue';
import type { ActiveWorkflow } from '@/composables/useWorkflowBuilder';
import type { StartOutcome } from '@/composables/workflow/useWorkflowStatusRefresh';

type Toast = (message: string, type: 'success' | 'error' | 'warning' | 'info') => unknown;

export interface RunnerSelectionDeps {
  t: (key: string) => string;
  showToast: Toast;
  navigateToRunner: () => void;
  activeWorkflows: Ref<ActiveWorkflow[]>;
  currentWorkflow: Ref<ActiveWorkflow | null>;
  executingWorkflow: Ref<boolean>;
  startWorkflow: (workflowId: string) => Promise<StartOutcome<ActiveWorkflow>>;
  /** Reads a status and displays it, unless `wanted` says when it arrives that something newer replaced it. */
  getWorkflowStatus: (workflowId: string, wanted?: () => boolean) => Promise<ActiveWorkflow | null>;
  /**
   * False while the selected company and the one whose lists are on screen disagree (#21520): a Start
   * would carry the NEW company's X-Organization-Id for a workflow loaded under the OLD one. The caller
   * tells the user; this only refuses. Omitted = always agrees.
   */
  companyAgrees?: () => boolean;
  /** Reload the workflow lists (the builder's refresh-all). */
  reload?: () => Promise<unknown>;
  /** Reload the list of active workflows only. */
  loadActive?: () => Promise<unknown>;
}

export function useRunnerSelection(deps: RunnerSelectionDeps) {
  let selectSeq = 0;
  let selectedId = '';
  /** Started by the server's word, while no status read since then says how it stands (#21142). */
  const accepted = ref(new Set<string>());
  /** Accepted starts per workflow. A read sent before the latest one answers with the state from before it. */
  const starts = new Map<string, number>();

  function selectionFailed(): false {
    deps.showToast(deps.t('workflow.builder.selectFailed'), 'error');
    return false;
  }

  /**
   * Fetch the server status; a rejected lookup counts as a failed one. An answer to a read sent before a start
   * that was accepted meanwhile is not displayed and says nothing about that start (#21142).
   */
  async function fetchStatus(workflowId: string, wanted: () => boolean = () => true): Promise<ActiveWorkflow | null> {
    const sentAfter = starts.get(workflowId);
    const current = () => starts.get(workflowId) === sentAfter;
    try {
      const status = await deps.getWorkflowStatus(workflowId, () => current() && wanted());
      if (status && current()) accepted.value.delete(workflowId);
      return status;
    } catch {
      return null;
    }
  }

  /**
   * Make *workflowId* the runner's current workflow. A listed entry is shown at once, then the
   * server status replaces it (a listed not-started entry can be stale); the entry stays only when
   * the fetch fails. A lookup that finishes after a newer select, or after this workflow was started,
   * is not displayed: it would show another workflow, or the state from before the start (#21142).
   */
  async function selectWorkflow(workflowId: string): Promise<boolean> {
    const mine = ++selectSeq;
    selectedId = workflowId;
    const local = deps.activeWorkflows.value.find((wf) => wf.workflow_id === workflowId);
    if (local) deps.currentWorkflow.value = local;
    const fetched = await fetchStatus(workflowId, () => mine === selectSeq);
    if (mine !== selectSeq) return false;
    return fetched ? true : selectionFailed();
  }

  /** Open the runner on *workflowId* (the runner shows first, the load follows, #1367). */
  async function handleViewWorkflow(workflowId: string): Promise<boolean> {
    deps.navigateToRunner();
    return selectWorkflow(workflowId);
  }

  /** Note an accepted start, and tell the user what the start came to by its own status read. */
  function reportStart(workflowId: string, { started, workflow }: StartOutcome<ActiveWorkflow>, startedText: string): void {
    if (!started) {
      deps.showToast(deps.t('workflow.builder.startFailed'), 'error');
      return;
    }
    starts.set(workflowId, (starts.get(workflowId) ?? 0) + 1);
    if (selectedId === workflowId) selectSeq++; // its lookup from before the start has nothing left to report
    if (!workflow) accepted.value.add(workflowId);
    if (workflow?.started_at) deps.showToast(startedText, 'success');
    else deps.showToast(deps.t('workflow.builder.startUnconfirmed'), 'warning');
  }

  /** After a cancel: a start that was not confirmed may be readable now, so Cancel does not stay for good. */
  async function rereadUnconfirmed(workflowId: string): Promise<void> {
    // Another workflow may have been opened while the cancel was on its way: it stays on screen.
    const shown = () => deps.currentWorkflow.value?.workflow_id === workflowId;
    if (accepted.value.has(workflowId)) await fetchStatus(workflowId, shown);
  }

  async function handleStartWorkflow(workflowId: string): Promise<void> {
    if (deps.executingWorkflow.value || accepted.value.has(workflowId)) return;
    if (deps.companyAgrees && !deps.companyAgrees()) return;
    let outcome: StartOutcome<ActiveWorkflow>;
    try {
      outcome = await deps.startWorkflow(workflowId);
    } catch {
      // Whether the server took it is not known, so this is not reported as a failed start.
      deps.showToast(deps.t('workflow.builder.startUnconfirmed'), 'warning');
      return;
    }
    reportStart(workflowId, outcome, deps.t('workflow.builder.started'));
  }

  /** The runner's Refresh: the list, and the workflow on screen, which the list does not replace (#21142). */
  async function refreshRunner(): Promise<void> {
    const reloading = deps.loadActive?.();
    const shown = deps.currentWorkflow.value?.workflow_id;
    if (shown && !(await fetchStatus(shown))) deps.showToast(deps.t('workflow.builder.refreshFailed'), 'warning');
    await reloading;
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

  /** True while a start was accepted and its result is not known: offer Cancel, not a second Start. */
  const isStartAccepted = (workflowId?: string): boolean => Boolean(workflowId && accepted.value.has(workflowId));

  return {
    selectWorkflow, handleViewWorkflow, handleStartWorkflow, handleRestored, refreshRunner, isStartAccepted, reportStart,
    rereadUnconfirmed,
  };
}
