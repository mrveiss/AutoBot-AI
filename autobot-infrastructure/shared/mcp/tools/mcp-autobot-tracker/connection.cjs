// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Where the tracker scripts find Redis and the backend: the AUTOBOT_* settings, never an address of their own (#23898).

function required(name) {
  const value = process.env[name];
  if (!value) {
    throw new Error(`${name} is not set: export it, or load the project's .env, before running this script`);
  }
  return value;
}

function redisSocket() {
  return { host: required('AUTOBOT_REDIS_HOST'), port: parseInt(required('AUTOBOT_REDIS_PORT'), 10) };
}

function backendUrl() {
  return `https://${required('AUTOBOT_BACKEND_HOST')}:${required('AUTOBOT_BACKEND_TLS_PORT')}`;
}

module.exports = { redisSocket, backendUrl };
