// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// The TypeScript side of ../connection.cjs, the one place the tracker finds Redis (#19389).
import { createRequire } from 'module';
import { createClient } from 'redis';

type TrackerDatabase = 'mcp_tracker' | 'knowledge' | 'main' | 'audit';

type ClientOptions = NonNullable<Parameters<typeof createClient>[0]> & { database: number };

const connection = createRequire(import.meta.url)('../connection.cjs') as {
  redisClientOptions: (database: number, socketOptions?: { connectTimeout?: number; reconnectStrategy?: false }) => ClientOptions;
  redisDatabase: (name: TrackerDatabase) => number;
  warnIfKeysNotMoved: (factory: typeof createClient) => Promise<void>;
};

export const redisClientOptions = connection.redisClientOptions;
export const redisDatabase = connection.redisDatabase;

/** Client options for the tracker's own database. */
export const trackerRedisConfig = () => redisClientOptions(redisDatabase('mcp_tracker'));

export const warnIfKeysNotMoved = () => connection.warnIfKeysNotMoved(createClient);
