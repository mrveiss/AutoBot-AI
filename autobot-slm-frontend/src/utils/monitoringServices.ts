// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * A read from Prometheus or Grafana, the console's one way to ask them something (#22158).
 *
 * They are services of their own behind the console's nginx. No SLM bearer token applies to them and
 * none may reach them, so neither canonical client can address them.
 */
export function readMonitoringService(address: string, init?: RequestInit): Promise<Response> {
  // eslint-disable-next-line no-restricted-syntax -- Prometheus and Grafana take no SLM token, see above
  return fetch(address, init)
}
