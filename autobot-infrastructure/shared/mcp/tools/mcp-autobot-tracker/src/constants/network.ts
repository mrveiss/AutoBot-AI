// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Network Constants for MCP AutoBot Tracker
 * =========================================
 *
 * Centralized network configuration to eliminate hardcoded IPs and URLs.
 * Mirrors the Python network_constants.py structure for consistency.
 *
 * Usage:
 *   import { NetworkConstants, ServiceURLs } from './constants/network';
 *   const redisHost = NetworkConstants.REDIS_VM_IP;  // the Redis client takes host/port, not a URL
 */

/**
 * A port override: the canonical AUTOBOT_* name first, then the legacy bare name, then the default.
 * ``||`` not ``??``: an empty variable falls through, as it did before, instead of parsing to NaN.
 */
const port = (canonical: string, legacy: string, fallback: string): number =>
  parseInt(process.env[canonical] || process.env[legacy] || fallback, 10);

/**
 * A host override: the canonical AUTOBOT_* name first, then the legacy bare name, which is a
 * deprecated fallback kept for one release (#19800). Empty when neither is set.
 */
const host = (canonical: string, legacy: string): string => process.env[canonical] || process.env[legacy] || '';

/**
 * Core network configuration constants
 */
export const NetworkConstants = {
  // Main machine (WSL)
  MAIN_MACHINE_IP: host('AUTOBOT_BACKEND_HOST', 'MAIN_MACHINE_IP'),

  // VM Infrastructure IPs: the SSOT's AUTOBOT_* name (VMConfig alias) first
  FRONTEND_VM_IP: host('AUTOBOT_FRONTEND_HOST', 'FRONTEND_VM_IP'),
  NPU_WORKER_VM_IP: host('AUTOBOT_NPU_WORKER_HOST', 'NPU_WORKER_VM_IP'),
  REDIS_VM_IP: host('AUTOBOT_REDIS_HOST', 'REDIS_VM_IP'), // display only
  AI_STACK_VM_IP: host('AUTOBOT_AI_STACK_HOST', 'AI_STACK_VM_IP'),
  BROWSER_VM_IP: host('AUTOBOT_BROWSER_SERVICE_HOST', 'BROWSER_VM_IP'),

  // Local/Localhost addresses
  LOCALHOST_IP: '127.0.0.1',
  LOCALHOST_NAME: 'localhost',

  // Standard ports: the SSOT's AUTOBOT_* name (PortConfig alias) first; the bare name is a
  // deprecated fallback kept for one release (#19489).
  BACKEND_PORT: port('AUTOBOT_BACKEND_PORT', 'BACKEND_PORT', '8001'),
  FRONTEND_PORT: port('AUTOBOT_FRONTEND_PORT', 'FRONTEND_PORT', '5173'),
  REDIS_PORT: port('AUTOBOT_REDIS_PORT', 'REDIS_PORT', '6379'),
  OLLAMA_PORT: port('AUTOBOT_OLLAMA_PORT', 'OLLAMA_PORT', '11434'),
  VNC_PORT: port('AUTOBOT_VNC_PORT', 'VNC_PORT', '6080'),
  BROWSER_SERVICE_PORT: port('AUTOBOT_BROWSER_SERVICE_PORT', 'BROWSER_SERVICE_PORT', '9001'),
  AI_STACK_PORT: port('AUTOBOT_AI_STACK_PORT', 'AI_STACK_PORT', '8080'),
  NPU_WORKER_PORT: port('AUTOBOT_NPU_WORKER_PORT', 'NPU_WORKER_PORT', '8081'), // Linux NPU worker (VM2)
  NPU_WORKER_WINDOWS_PORT: port('AUTOBOT_NPU_WORKER_WINDOWS_PORT', 'NPU_WORKER_WINDOWS_PORT', '8082'), // Windows NPU worker (primary)
} as const;

/**
 * Pre-built service URLs for common AutoBot services
 */
export const ServiceURLs = {
  // Backend API URLs
  BACKEND_API: `http://${NetworkConstants.MAIN_MACHINE_IP}:${NetworkConstants.BACKEND_PORT}`,
  BACKEND_LOCAL: `http://${NetworkConstants.LOCALHOST_NAME}:${NetworkConstants.BACKEND_PORT}`,

  // Frontend URLs
  FRONTEND_VM: `http://${NetworkConstants.FRONTEND_VM_IP}:${NetworkConstants.FRONTEND_PORT}`,
  FRONTEND_LOCAL: `http://${NetworkConstants.LOCALHOST_NAME}:${NetworkConstants.FRONTEND_PORT}`,

  // No Redis URLs (#19232): the monitor's Redis check connects with host/port, and a
  // second Redis URL builder is what #19232 removed everywhere else.

  // Ollama LLM URLs
  OLLAMA_LOCAL: `http://${NetworkConstants.LOCALHOST_NAME}:${NetworkConstants.OLLAMA_PORT}`,
  OLLAMA_MAIN: `http://${NetworkConstants.MAIN_MACHINE_IP}:${NetworkConstants.OLLAMA_PORT}`,

  // VNC Desktop URLs
  VNC_DESKTOP: `http://${NetworkConstants.MAIN_MACHINE_IP}:${NetworkConstants.VNC_PORT}/vnc.html`,
  VNC_LOCAL: `http://${NetworkConstants.LOCALHOST_NAME}:${NetworkConstants.VNC_PORT}/vnc.html`,

  // Browser automation service
  BROWSER_SERVICE: `http://${NetworkConstants.BROWSER_VM_IP}:${NetworkConstants.BROWSER_SERVICE_PORT}`,

  // AI Stack service
  AI_STACK_SERVICE: `http://${NetworkConstants.AI_STACK_VM_IP}:${NetworkConstants.AI_STACK_PORT}`,

  // NPU Worker services
  NPU_WORKER_SERVICE: `http://${NetworkConstants.NPU_WORKER_VM_IP}:${NetworkConstants.NPU_WORKER_PORT}`,
  NPU_WORKER_WINDOWS_SERVICE: `http://${NetworkConstants.MAIN_MACHINE_IP}:${NetworkConstants.NPU_WORKER_WINDOWS_PORT}`,
} as const;

/**
 * Service health check endpoints
 */
export const HealthCheckEndpoints = {
  FRONTEND: `${ServiceURLs.FRONTEND_VM}/health`,
  NPU_WORKER: `${ServiceURLs.NPU_WORKER_SERVICE}/health`,
  NPU_WORKER_WINDOWS: `${ServiceURLs.NPU_WORKER_WINDOWS_SERVICE}/health`,
  REDIS: `${NetworkConstants.REDIS_VM_IP}:${NetworkConstants.REDIS_PORT}`,  // display only: PING over host/port
  AI_STACK: `${ServiceURLs.AI_STACK_SERVICE}/health`,
  BROWSER: `${ServiceURLs.BROWSER_SERVICE}/health`,
  BACKEND: `${ServiceURLs.BACKEND_API}/api/system/health`,
} as const;
