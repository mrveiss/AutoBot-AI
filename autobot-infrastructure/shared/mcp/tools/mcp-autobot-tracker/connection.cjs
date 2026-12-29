// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Where the tracker finds Redis and the backend: the shared settings, never an address or number of its own (#23898, #19389).

const fs = require('fs');
const tls = require('tls');

function required(name, remedy = 'export it, or run ". ./redis-env.sh" in the tracker directory first') {
  const value = process.env[name];
  if (!value) {
    throw new Error(`${name} is not set: ${remedy}`);
  }
  return value;
}

// The first of the names set to a non-blank value: the precedence the platform's Redis client uses.
function firstSet(...names) {
  return names.map((name) => (process.env[name] || '').trim()).find(Boolean);
}

// The words autobot_shared/env_utils.py reads. Any other value stops the tracker: guessing "off" would connect in plain text.
function redisTls() {
  const value = (firstSet('AUTOBOT_REDIS_TLS_ENABLED') || '').toLowerCase();
  if (['1', 'true', 'yes', 'on'].includes(value)) return true;
  if (['', '0', 'false', 'no', 'off'].includes(value)) return false;
  throw new Error('AUTOBOT_REDIS_TLS_ENABLED must be 1, true, yes, on, 0, false, no, off or empty');
}

// Host and port only: safe to show in a report.
function redisSocket() {
  const host = required('AUTOBOT_REDIS_HOST');
  const port = redisTls()
    ? required('AUTOBOT_REDIS_TLS_PORT', 'set AUTOBOT_REDIS_TLS_PORT in .env and run the installer again')
    : required('AUTOBOT_REDIS_PORT');
  return { host, port: parseInt(port, 10) };
}

const TLS_FILES = { ca: 'AUTOBOT_TLS_CA_PATH', cert: 'AUTOBOT_TLS_CERT_PATH', key: 'AUTOBOT_TLS_KEY_PATH' };

// Everything createClient needs. It holds the password and the key: never print it.
function redisClientOptions(database, socketOptions = {}) {
  const socket = { ...redisSocket(), ...socketOptions };
  if (redisTls()) {
    socket.tls = true;
    for (const [option, setting] of Object.entries(TLS_FILES)) {
      const file = firstSet(setting);
      if (file) socket[option] = fs.readFileSync(file, 'utf8');
    }
  }
  const password = firstSet('REDIS_PASSWORD', 'AUTOBOT_REDIS_PASSWORD');
  if (!password) return { socket, database };
  const username = firstSet('REDIS_USERNAME', 'AUTOBOT_REDIS_USERNAME');
  return { socket, database, password, ...(username ? { username } : {}) };
}

// One PING against the tracker's database, for the installer and its test script.
// One attempt: an unreachable server is an answer here, not a wait without end.
async function pingRedis(createClient) {
  const client = createClient(redisClientOptions(redisDatabase('mcp_tracker'), { reconnectStrategy: false }));
  client.on('error', (err) => console.error('Redis Error:', err.message));
  await client.connect();
  try {
    await client.ping();
  } finally {
    await client.quit();
  }
}

// redis-env.sh derives these numbers from redis-databases.yaml (#19389).
const DATABASE_SETTINGS = {
  mcp_tracker: 'MCP_TRACKER_REDIS_DB',
  knowledge: 'MCP_TRACKER_REDIS_KNOWLEDGE_DB',
  main: 'MCP_TRACKER_REDIS_MAIN_DB',
  audit: 'MCP_TRACKER_REDIS_AUDIT_DB',
};

function redisDatabase(name) {
  const setting = DATABASE_SETTINGS[name];
  if (!setting) throw new Error(`the tracker uses no Redis database named ${name}`);
  const value = required(setting);
  if (!/^\d+$/.test(value)) throw new Error(`${setting} is not a Redis database number`);
  return Number(value);
}

// The tracker's fixed-name keys. Before #19389 it kept them in the audit database.
const TRACKER_KEYS = [
  'chat:sessions', 'tasks:all', 'errors:all', 'warnings:all', 'alerts:all',
  'system:health_checks', 'reports:periodic', 'analyses:all', 'validations:all',
];

// Says so when tracker keys are still in the old database, so the new one does not just look empty.
// Read only: nothing is moved or deleted here; a move needs an approved request (#17038).
async function warnIfKeysNotMoved(createClient) {
  try {
    const current = redisDatabase('mcp_tracker');
    const old = redisDatabase('audit');
    // One attempt: an unreachable server gives a warning here, not a start-up that never ends.
    const client = createClient(redisClientOptions(old, { reconnectStrategy: false }));
    client.on('error', (err) => console.error('Redis Error:', err.message));
    await client.connect();
    try {
      const found = await client.exists(TRACKER_KEYS);
      if (found > 0) {
        console.error(
          `WARNING: ${found} tracker key(s) from before #19389 are still in Redis DB ${old} (audit). ` +
            `The tracker now uses DB ${current} and does not show them until they are moved by an approved request.`
        );
      }
    } finally {
      await client.quit();
    }
  } catch (error) {
    console.error(`Could not check for tracker keys left in the old database: ${error.message}`);
  }
}

function backendUrl() {
  return `https://${required('AUTOBOT_BACKEND_HOST')}:${required('AUTOBOT_BACKEND_TLS_PORT')}`;
}

// The deployment's own CA, when configured, in addition to the usual ones: `ca` replaces the whole list.
function backendCa() {
  const path = process.env.AUTOBOT_TLS_CA_PATH;
  return path ? [...tls.rootCertificates, fs.readFileSync(path, 'utf8')] : undefined;
}

module.exports = {
  redisSocket,
  redisClientOptions,
  redisDatabase,
  pingRedis,
  warnIfKeysNotMoved,
  backendUrl,
  backendCa,
};
