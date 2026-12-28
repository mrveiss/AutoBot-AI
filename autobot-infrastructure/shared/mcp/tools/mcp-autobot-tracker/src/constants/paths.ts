// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Path Constants for MCP AutoBot Tracker
 * ======================================
 *
 * Centralized path configuration to eliminate hardcoded paths.
 * The project root and the log directory come from redis-env.sh, which the installer also uses.
 *
 * Usage:
 *   import { PathConstants } from './constants/paths';
 *   const logPath = PathConstants.BACKEND_LOG;
 */

import * as path from 'path';
import * as os from 'os';

const required = (name: string): string => {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set: run the installer again, or ". ./redis-env.sh"`);
  return value;
};

// Resolved once, by redis-env.sh: a second guess from this file's location pointed somewhere else.
const PROJECT_ROOT = required('MCP_TRACKER_PROJECT_ROOT');
const LOGS_DIR = required('MCP_TRACKER_LOG_DIR');

/**
 * Centralized path constants - NO HARDCODED PATHS
 */
export const PathConstants = {
  // Project root
  PROJECT_ROOT,

  // Core directories
  CONFIG_DIR: path.join(PROJECT_ROOT, 'config'),
  DATA_DIR: path.join(PROJECT_ROOT, 'data'),
  LOGS_DIR,
  DOCS_DIR: path.join(PROJECT_ROOT, 'docs'),
  SRC_DIR: path.join(PROJECT_ROOT, 'src'),
  TESTS_DIR: path.join(PROJECT_ROOT, 'tests'),
  BACKEND_DIR: path.join(PROJECT_ROOT, 'backend'),
  FRONTEND_DIR: path.join(PROJECT_ROOT, 'autobot-vue'),

  // Data subdirectories
  CONVERSATIONS_DIR: path.join(PROJECT_ROOT, 'data', 'conversations'),
  CHAT_HISTORY_DIR: path.join(PROJECT_ROOT, 'data', 'chat_history'),
  SECURITY_DATA_DIR: path.join(PROJECT_ROOT, 'data', 'security'),
  CHECKPOINTS_DIR: path.join(PROJECT_ROOT, 'data', 'checkpoints'),

  // Log file paths
  BACKEND_LOG: path.join(LOGS_DIR, 'backend.log'),
  FRONTEND_LOG: path.join(LOGS_DIR, 'frontend.log'),
  REDIS_LOG: path.join(LOGS_DIR, 'redis.log'),
  CHAT_LOG: path.join(LOGS_DIR, 'chat.log'),

  // User home directory
  USER_HOME: os.homedir(),
} as const;

/**
 * Helper function to get config file path
 */
export function getConfigPath(...parts: string[]): string {
  return path.join(PathConstants.CONFIG_DIR, ...parts);
}

/**
 * Helper function to get data file path
 */
export function getDataPath(...parts: string[]): string {
  return path.join(PathConstants.DATA_DIR, ...parts);
}

/**
 * Helper function to get log file path
 */
export function getLogPath(...parts: string[]): string {
  return path.join(PathConstants.LOGS_DIR, ...parts);
}
