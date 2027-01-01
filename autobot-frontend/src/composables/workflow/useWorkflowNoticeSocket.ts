// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The builder's session socket for workflow notices (#24512).
 *
 * Reconnecting, its limits and the backoff are `useWebSocket`'s own. This adds what the builder needs on top:
 * no retry after a refusal or once the sign-in is gone, a `noticesDown` flag for a drop that lasts, and one
 * re-read after a drop, because a notice sent while the socket was down is not sent again.
 */
import { getCurrentScope, onScopeDispose, ref } from 'vue';
import { getBackendWsUrl } from '@/config/ssot-config';
import { useWebSocket } from '@/composables/useWebSocket';
import { useNotificationBus } from '@/composables/useNotificationBus';
import i18n from '@/i18n';
import { useUserStore } from '@/stores/useUserStore';
import { buildAuthenticatedWsSubprotocols } from '@/utils/buildAuthenticatedWsUrl';
import { createLogger } from '@/utils/debugUtils';

const logger = createLogger('useWorkflowNoticeSocket');

/** A shorter drop shows nothing: the first retry comes after `useWebSocket`'s one second. */
export const NOTICES_DOWN_AFTER_MS = 3000;

/** "No" besides 1000 and 1008, which `useWebSocket` never retries: 4001 not an admin, 4403 not this company. */
const REFUSAL_CLOSE_CODES: ReadonlySet<number> = new Set([4001, 4403]);

export interface WorkflowNoticeSocketOptions {
  onFrame: (frame: Record<string, unknown>) => void;
  /** Reads again what a missed notice may have changed; false when that read failed. */
  reread: () => Promise<boolean>;
}

/** A retry without a valid sign-in could only be refused again. */
function signedIn(): boolean {
  const user = useUserStore();
  return !!user.authState.token && !user.isTokenExpired();
}

/** One outage of the socket: `noticesDown` turns on only if it lasts, and `takeDrop` answers once. */
function useOutage() {
  const noticesDown = ref(false);
  let dropped = false;
  let downTimer: ReturnType<typeof setTimeout> | null = null;

  function clearNotice(): void {
    if (downTimer) clearTimeout(downTimer);
    downTimer = null;
    noticesDown.value = false;
  }

  /** Every failed attempt closes too: one timer per outage, so the notice appears (and is announced) once. */
  function markDown(): void {
    dropped = true;
    if (downTimer || noticesDown.value) return;
    downTimer = setTimeout(() => {
      downTimer = null;
      noticesDown.value = true;
    }, NOTICES_DOWN_AFTER_MS);
  }

  /** Ends the outage; true when there was one. */
  function takeDrop(): boolean {
    const had = dropped;
    dropped = false;
    clearNotice();
    return had;
  }

  if (getCurrentScope()) onScopeDispose(clearNotice);

  return { noticesDown, markDown, takeDrop };
}

export function useWorkflowNoticeSocket(o: WorkflowNoticeSocketOptions) {
  const { showToast } = useNotificationBus();
  const url = ref('');
  const outage = useOutage();

  async function rereadAfterDrop(): Promise<void> {
    let read = false;
    try {
      read = await o.reread();
    } catch (e) {
      logger.warn('Re-read after reconnect failed:', e);
    }
    if (!read) showToast(i18n.global.t('workflow.views.failedToLoad'), 'warning');
  }

  function onOpen(): void {
    if (outage.takeDrop()) void rereadAfterDrop();
  }

  function onMessage(data: unknown): void {
    if (typeof data !== 'string') return;
    try {
      o.onFrame(JSON.parse(data));
    } catch (e) {
      logger.error('Failed to parse WebSocket message:', e);
    }
  }

  const socket = useWebSocket(url, {
    autoConnect: false,
    // #17009: the endpoint authenticates; the token travels as the bearer subprotocol (#16457)
    protocols: () => buildAuthenticatedWsSubprotocols() ?? undefined,
    parseJSON: false,
    shouldReconnect: (event) => !REFUSAL_CLOSE_CODES.has(event.code) && signedIn(),
    onMessage,
    onOpen,
    // `current` is false for a socket this composable closed itself: that is not an outage.
    onClose: (_event, { current }) => {
      if (current) outage.markDown();
    },
  });

  /** Forget the outage of the socket being left: its session is not the next one's. */
  function disconnect(): void {
    outage.takeDrop();
    socket.disconnect();
  }

  function connect(sessionId: string): void {
    disconnect();
    url.value = `${getBackendWsUrl()}/api/workflow-automation/workflow_ws/${sessionId}`;
    socket.connect();
  }

  return { isConnected: socket.isConnected, noticesDown: outage.noticesDown, connect, disconnect };
}
