# Secrets Management System Implementation Plan

**GitHub Issue:** [#211](https://github.com/mrveiss/AutoBot-AI/issues/211)
**Date**: August 17, 2025
**Priority**: High
**Status:** 🔄 **IN PROGRESS**

> **Implementation note (encryption at rest).** This document is the design plan. The
> shipped implementation (`autobot-backend/services/secrets_service.py`) encrypts stored
> secrets with **Fernet** (AES-128-CBC + HMAC-SHA256, an authenticated symmetric scheme),
> not the AES-256-GCM described in the design below. Treat the AES-256-GCM / per-user
> master-key / PBKDF2 design as the target, not current behavior. Tracked in
> [#9894](https://github.com/mrveiss/AutoBot-AI/issues/9894).

## Chat commands (`/secrets`)

`/secrets list|add|show|delete|transfer|types` call the Secrets routes' own functions (`autobot-backend/slash_secrets_command.py`, #24470):

- The chat and the Secrets page share one implementation: the caller is the person signed in on the chat request, and the administrator check, rate limit, ownership, name rules, audit records and delete rule are the routes'. A turn without such a request is refused.
- A command that looks a secret up by name also records the list, and asks for the Secrets page when several secrets share the name.
- No reply shows a value; `show` points to the Secrets page.
- On `POST /chats/{id}/message` and `POST /chat/direct`, a `/secrets` command is taken as typed, answered without a model, and stored and logged with the value masked.
- The browser shows `/secrets **********` while it waits, then takes over the text the server stored (the reply's `user_message_text`). A saved copy of a chat (`POST /chats/{id}/save`) is masked the same way.

### Slash commands on other ways in (#24482)

Commands run on the chat's workflow routes only; the rules are in `autobot-backend/chat_command_gate.py`.

- A command AutoBot has (`/secrets`, or a word `parse_command` knows) is answered with "Commands that start with `/` are not available here", and is not stored or sent to a model, on: the other chat routes (`/chat`, `/chat/message`, `/chat/stream`, `/chat/compare`, the AI Stack chat routes), the embed widget, Telegram and WhatsApp, the overseer, the event WebSocket, the resume route's free text, the goal and task routes (`/agent/goal` and its orchestrated and coordinated forms, the intelligent agent routes, A2A tasks), the orchestration execute and plan routes, and workflow creation from chat. A line that only begins like one ("/tmp is full") is an ordinary message there.
- The OpenAI and Anthropic compatible APIs refuse `/secrets` only, when it is the newest user turn; the client's other commands are its own. A `/secrets` line in an older turn is masked before the conversation reaches a model, so the client can go on. The AI Stack integration chat masks its `context` and `chat_history` the same way.
- A saved copy of a chat and an imported conversation are stored with `/secrets` lines masked.
- With the Overseer switched on, the chat sends a command AutoBot has the ordinary way, where it runs.
- A command is read at the beginning of a message, unseen characters before it included; the server and the browser share the table of cases `chat_command_cases_24482.json`.
- The browser offers no retry for a `/secrets` message, because the stored text is not what was typed.

The chat's assessment commands (`/scan`, `/security`) follow the same rules as their page. The chat routes that take the chat's id in the request body apply the same check as `/chats/{id}/message`, which follows the configured enforcement mode; a chat that has no file yet gets its owner written to its file with its first message, after every refusal. The intelligent agent and orchestration goal routes ask the same permission as `/agent/goal`.

## Overview

The AutoBot system requires a comprehensive secrets management system to securely handle SSH keys, passwords, API keys, and other sensitive credentials needed for agents to access resources. This system must support both GUI-based management and chat-scoped secrets with proper isolation and transfer capabilities.

## Requirements

### Functional Requirements

#### 1. Dual-Scope Secret Management
- **General Secrets**: Available across all chat sessions
- **Chat-Scoped Secrets**: Limited to single conversation use
- **Transfer Capability**: Move chat secrets to general pool when needed
- **Isolation**: Chat secrets only accessible within originating conversation

#### 2. Multiple Input Methods
- **GUI Secrets Management Tab**: Central management interface
- **Chat-Based Entry**: Add secrets through conversation commands
- **Import/Export**: Bulk secret operations
- **API Integration**: Programmatic secret management

#### 3. Secret Types Support
- **SSH Keys**: Private/public key pairs
- **Passwords**: Plain text credentials with encryption
- **API Keys**: Service authentication tokens
- **Certificates**: X.509 certificates and CA bundles
- **Connection Strings**: Database and service URLs
- **Custom Fields**: User-defined secret types

#### 4. Security Features
- **Encryption at Rest**: authenticated symmetric encryption for stored secrets (shipped: Fernet / AES-128-CBC + HMAC-SHA256; AES-256-GCM is the design target — see implementation note above)
- **Access Control**: Role-based secret access
- **Audit Logging**: Track secret usage and modifications
- **Expiration Management**: Time-based secret expiration
- **Rotation Alerts**: Notify when secrets need rotation

#### 5. Chat Cleanup Integration
- **Deletion Dialog**: Prompt for secret/file transfer or deletion
- **Batch Operations**: Handle multiple secrets during chat cleanup
- **Confirmation Flows**: Prevent accidental secret loss
- **Backup Options**: Export secrets before deletion

### Non-Functional Requirements

#### 1. Security
- **Zero-Knowledge Architecture**: Server cannot decrypt secrets without user key
- **Memory Protection**: Clear sensitive data from memory after use
- **Secure Transmission**: TLS encryption for all secret operations
- **HSM Integration**: Support for hardware security modules (future)

#### 2. Performance
- **Fast Retrieval**: Sub-100ms secret access time
- **Efficient Storage**: Minimal storage overhead
- **Caching Strategy**: Secure in-memory caching with TTL
- **Scalability**: Support 10,000+ secrets per user

#### 3. Usability
- **Intuitive Interface**: Clear secret management workflows
- **Search/Filter**: Quick secret discovery
- **Auto-categorization**: Smart secret type detection
- **Integration Hints**: Suggest secrets for specific contexts

## System Architecture

### Database Schema

```sql
-- Secrets table with encryption metadata
CREATE TABLE secrets (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(255) NOT NULL,
    description TEXT,
    secret_type VARCHAR(50) NOT NULL,
    scope VARCHAR(20) NOT NULL CHECK (scope IN ('general', 'chat')),
    chat_id VARCHAR(255), -- NULL for general secrets
    user_id VARCHAR(255) NOT NULL,
    encrypted_value BYTEA NOT NULL,
    encryption_key_id VARCHAR(255) NOT NULL,
    metadata JSONB DEFAULT '{}',
    expires_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    last_accessed_at TIMESTAMP WITH TIME ZONE,
    access_count INTEGER DEFAULT 0,
    CONSTRAINT unique_name_per_scope UNIQUE (name, scope, chat_id, user_id)
);

-- Secret access audit log
CREATE TABLE secret_access_log (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    secret_id UUID REFERENCES secrets(id) ON DELETE CASCADE,
    user_id VARCHAR(255) NOT NULL,
    chat_id VARCHAR(255),
    action VARCHAR(50) NOT NULL, -- 'read', 'write', 'delete', 'transfer'
    ip_address INET,
    user_agent TEXT,
    access_time TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    additional_data JSONB DEFAULT '{}'
);

-- Encryption keys for secret encryption
CREATE TABLE encryption_keys (
    id VARCHAR(255) PRIMARY KEY,
    key_data BYTEA NOT NULL,
    algorithm VARCHAR(50) NOT NULL DEFAULT 'AES256',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    is_active BOOLEAN DEFAULT TRUE
);

-- Secret sharing permissions (future)
CREATE TABLE secret_permissions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    secret_id UUID REFERENCES secrets(id) ON DELETE CASCADE,
    granted_to_user_id VARCHAR(255) NOT NULL,
    granted_by_user_id VARCHAR(255) NOT NULL,
    permission_type VARCHAR(20) NOT NULL CHECK (permission_type IN ('read', 'write')),
    expires_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
```

### Backend Components

#### 1. Secrets Service (`src/services/secrets_service.py`)
```python
class SecretsService:
    """Core secrets management service with encryption/decryption"""

    async def create_secret(self, name: str, value: str, secret_type: str,
                          scope: str, chat_id: Optional[str] = None) -> Secret
    async def get_secret(self, secret_id: str, user_id: str, chat_id: Optional[str] = None) -> Secret
    async def list_secrets(self, user_id: str, scope: Optional[str] = None,
                         chat_id: Optional[str] = None) -> List[Secret]
    async def update_secret(self, secret_id: str, **updates) -> Secret
    async def delete_secret(self, secret_id: str, user_id: str) -> bool
    async def transfer_secret(self, secret_id: str, from_scope: str, to_scope: str) -> Secret
    async def rotate_secret(self, secret_id: str, new_value: str) -> Secret
```

#### 2. Encryption Service (`src/services/encryption_service.py`)
```python
class EncryptionService:
    """Handles encryption/decryption of sensitive data"""

    def encrypt_secret(self, plaintext: str, key_id: str) -> bytes
    def decrypt_secret(self, ciphertext: bytes, key_id: str) -> str
    def generate_key(self) -> str
    def rotate_keys(self) -> None
```

#### 3. API Endpoints (`autobot-backend/api/secrets.py`)
```python
@router.post("/secrets")
async def create_secret(request: CreateSecretRequest) -> SecretResponse

@router.get("/secrets")
async def list_secrets(scope: Optional[str] = None, chat_id: Optional[str] = None) -> List[SecretResponse]

@router.get("/secrets/{secret_id}")
async def get_secret(secret_id: str) -> SecretResponse

@router.put("/secrets/{secret_id}")
async def update_secret(secret_id: str, request: UpdateSecretRequest) -> SecretResponse

@router.delete("/secrets/{secret_id}")
async def delete_secret(secret_id: str) -> MessageResponse

@router.post("/secrets/{secret_id}/transfer")
async def transfer_secret(secret_id: str, request: TransferSecretRequest) -> SecretResponse

@router.get("/secrets/{secret_id}/audit")
async def get_secret_audit_log(secret_id: str) -> List[AuditLogEntry]
```

### Frontend Components

#### 1. Secrets Management Tab (`autobot-frontend/src/components/SecretsManager.vue`)
```vue
<template>
  <div class="secrets-manager">
    <!-- Secret list with search/filter -->
    <div class="secrets-list">
      <SecretsList
        :secrets="filteredSecrets"
        @edit="editSecret"
        @delete="deleteSecret"
        @transfer="transferSecret"
      />
    </div>

    <!-- Add/Edit secret form -->
    <SecretForm
      v-if="showForm"
      :secret="selectedSecret"
      @save="saveSecret"
      @cancel="closeForm"
    />

    <!-- Bulk operations -->
    <BulkSecretsOperations
      :selected-secrets="selectedSecrets"
      @export="exportSecrets"
      @delete="bulkDeleteSecrets"
    />
  </div>
</template>
```

#### 2. Chat Secret Commands Integration
```javascript
// In chat message processing
const secretCommands = {
  '/add-secret': handleAddSecretCommand,
  '/list-secrets': handleListSecretsCommand,
  '/use-secret': handleUseSecretCommand,
  '/transfer-secret': handleTransferSecretCommand
};

async function handleAddSecretCommand(command, args) {
  const [name, type, value] = args;
  await secretsService.createSecret({
    name,
    type,
    value,
    scope: 'chat',
    chatId: currentChatId
  });
}
```

#### 3. Secret Picker Component (`autobot-frontend/src/components/SecretPicker.vue`)
```vue
<template>
  <div class="secret-picker">
    <select v-model="selectedSecret" @change="onSecretSelected">
      <option value="">Select a secret...</option>
      <option
        v-for="secret in availableSecrets"
        :key="secret.id"
        :value="secret.id"
      >
        {{ secret.name }} ({{ secret.type }})
      </option>
    </select>
    <button @click="createNewSecret">+ New Secret</button>
  </div>
</template>
```

### Security Implementation

#### 1. Encryption Strategy
- **Master Key**: Per-user master key for secret encryption
- **Key Derivation**: PBKDF2 with user password + salt
- **Algorithm**: AES-256-GCM for authenticated encryption *(design target; shipped today is Fernet — AES-128-CBC + HMAC-SHA256)*
- **Key Rotation**: Quarterly automatic key rotation
- **Backup Keys**: Encrypted key backups for recovery

#### 2. Access Control
```python
class SecretAccessControl:
    def can_access_secret(self, user_id: str, secret: Secret, chat_id: Optional[str] = None) -> bool:
        # General secrets available to owner
        if secret.scope == 'general' and secret.user_id == user_id:
            return True

        # Chat secrets only available in originating chat
        if secret.scope == 'chat' and secret.chat_id == chat_id and secret.user_id == user_id:
            return True

        # Check shared permissions (future)
        return self.has_shared_permission(user_id, secret.id)
```

**Hosts kept as secrets** (`autobot-backend/api/user_ssh_hosts.py`, the one reader): the host list, the
SSH terminal and the Desktop controls look a host up with the caller and the chat they are in. A chat-scoped
host resolves in its own chat only, and its VNC password is read in the host's own scope. The Desktop and
host-list routes take the chat as the `chat_id` query parameter, and only from an administrator; the terminal
socket takes `conversation_id`. Deleting a host through `DELETE /api/infrastructure/hosts/{id}` writes the same
audit record as deleting a secret.

#### 3. Audit Logging
```python
async def log_secret_access(secret_id: str, user_id: str, action: str,
                          chat_id: Optional[str] = None, **metadata):
    await db.execute("""
        INSERT INTO secret_access_log
        (secret_id, user_id, chat_id, action, ip_address, user_agent, additional_data)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
    """, secret_id, user_id, chat_id, action,
        request.client.host, request.headers.get('user-agent'), metadata)
```

## Integration Points

### 1. Agent Integration
```python
class AgentSecretsIntegration:
    async def get_secrets_for_agent(self, agent_type: str, chat_id: str) -> Dict[str, str]:
        """Get relevant secrets for specific agent type"""
        secrets = await secrets_service.list_secrets(
            user_id=current_user.id,
            chat_id=chat_id
        )

        # Filter secrets by agent requirements
        agent_secrets = {}
        for secret in secrets:
            if self.is_secret_relevant_for_agent(secret, agent_type):
                decrypted_value = await secrets_service.decrypt_secret(secret.id)
                agent_secrets[secret.name] = decrypted_value

        return agent_secrets
```

### 2. Terminal Integration
```javascript
// Auto-inject SSH keys for terminal sessions
async function setupTerminalSecrets(sessionId, chatId) {
  const sshSecrets = await secretsService.getSecretsByType('ssh_key', chatId);

  for (const secret of sshSecrets) {
    await terminalService.injectSSHKey(sessionId, secret.name, secret.value);
  }
}
```

### 3. Chat Cleanup Integration
```javascript
async function handleChatDeletion(chatId) {
  const chatSecrets = await secretsService.getSecretsByScope('chat', chatId);

  if (chatSecrets.length > 0) {
    const result = await showSecretsCleanupDialog(chatSecrets);

    if (result.action === 'transfer') {
      for (const secretId of result.selectedSecrets) {
        await secretsService.transferSecret(secretId, 'chat', 'general');
      }
    } else if (result.action === 'delete') {
      for (const secretId of result.selectedSecrets) {
        await secretsService.deleteSecret(secretId);
      }
    }
  }
}
```

## Implementation Phases

### Phase 1: Core Infrastructure (2-3 hours)
1. ✅ Database schema creation and migrations
2. ✅ Basic encryption service implementation
3. ✅ Core secrets service with CRUD operations
4. ✅ Basic API endpoints

### Phase 2: Frontend Integration (3-4 hours)
1. ✅ Secrets management tab in GUI
2. ✅ Basic secret form for add/edit operations
3. ✅ Secret list with search and filtering
4. ✅ Chat command integration for secret operations

### Phase 3: Advanced Features (2-3 hours)
1. ✅ Chat cleanup integration with transfer dialogs
2. ✅ Secret picker component for agent integration
3. ✅ Audit logging and access tracking
4. ✅ Bulk operations and export functionality

### Phase 4: Security Hardening (1-2 hours)
1. ✅ Key rotation implementation
2. ✅ Access control refinement
3. ✅ Security testing and validation
4. ✅ Documentation and user guides

## Testing Strategy

### Unit Tests
- Encryption/decryption functionality
- Access control logic
- Secret transfer operations
- Database operations

### Integration Tests
- End-to-end secret creation and usage
- Chat cleanup with secret transfer
- Agent secret injection
- API endpoint testing

### Security Tests
- Encryption strength validation
- Access control bypass attempts
- Audit log integrity
- Key rotation testing

## Success Criteria

### Functional
- ✅ Create, read, update, delete secrets via GUI and chat
- ✅ Transfer secrets between scopes
- ✅ Automatic chat cleanup with secret handling
- ✅ Agent integration with appropriate secrets

### Security
- ✅ All secrets encrypted at rest with AES-256
- ✅ Zero plaintext secret storage
- ✅ Complete audit trail for all operations
- ✅ Proper access control enforcement

### Performance
- ✅ <100ms secret retrieval time
- ✅ <500ms for bulk operations
- ✅ Minimal memory footprint
- ✅ Efficient secret caching

## Risk Mitigation

### Security Risks
- **Key Compromise**: Regular key rotation and HSM integration
- **Data Breach**: Encryption at rest and in transit
- **Access Control Bypass**: Thorough testing and code review
- **Audit Log Tampering**: Signed audit logs and immutable storage

### Operational Risks
- **Key Loss**: Encrypted backup keys and recovery procedures
- **Performance Issues**: Caching strategy and database optimization
- **User Error**: Clear UI/UX and confirmation dialogs
- **Integration Failures**: Comprehensive testing and fallback mechanisms

This comprehensive secrets management system will provide secure, user-friendly credential handling for the AutoBot platform while maintaining proper isolation between chat sessions and enabling seamless agent integration.

## Operator Tools: the Four Legacy Secrets Importers (#22867, umbrella #10088)

These four modules move legacy secret stores onto the envelope store (`autobot_shared.secrets_envelope`). They are
**kept** as operator tools (owner decision, 2026-12-07; they handle credentials, so no agent removes them, #17038).
Only the SQLite importer has a product caller: the approval action `connector_vault_import`
([`connector_vault_import_action.py`](../../autobot-backend/services/connector_vault_import_action.py)), proposed from
`api/admin_connector_credentials.py` and run only after an admin approves it. That action loads the root key with
`secrets_envelope.load_root_key()`, awaits `import_sqlite_secrets`, commits the session itself and records counts only
(never the per-row failure text) on the approval. The other three have no caller outside the migration tests, which is
why a sweep sees them as unwired. None of the four has a CLI, a `__main__` block or an API route, and no builtin
maintenance or updater step calls the other three yet. Their supported invocation is therefore the entry function
itself, awaited once inside a maintenance step that owns one database session and commits it after the call. Wiring
them into the builtin maintenance path is not done by this section; it is tracked in #23122 (under #10088).

Common rules for all four:

- **Additive and idempotent.** A re-run skips rows already imported (a marker in `extra_data`, or a populated
  `sealed_value`), so running twice is safe. No source row is deleted; the legacy store stays intact for rollback.
- **Report, then commit.** Each returns a report with counts and a `failed` list of row ids with the reason (never a
  value). Read the report, then commit the session once. A row that fails to decrypt, or whose insert raises a
  SQLAlchemy error, is reported and skipped in its own savepoint. The PostgreSQL migrator is the exception to that
  guarantee: it catches only `IntegrityError`, so a `DataError` (or any other SQLAlchemy error) during its flush is not
  caught. Other exceptions are not caught either: a JSON row without `name` or `type` raises `KeyError`, and an
  unreadable or malformed source file raises while it is read. Such a call aborts with no report, so roll the session
  back, fix the source and run again (earlier runs stay committed).
- **Keys.** `root_key` is the decoded 32-byte key: pass `secrets_envelope.load_root_key()`, never the text of
  `AUTOBOT_SECRETS_ROOT_KEY` (url-safe base64) encoded as bytes, which would wrap every entry with a key the readers
  cannot reproduce. The legacy key each tool needs is named below.
  Take them from the secrets store or the service environment, never from a command line or a file in the repository.
- **When.** Run before the reader cutover that repoints each legacy reader at the envelope store, so the unified store
  is populated and verified first. **Freeze writes to the legacy store from the import until a verified replacement
  write path exists, not merely until the cutover is verified.**
  An import copies a row once: a rerun skips every row that already carries its marker, and the unified readers prefer
  the vault copy over the legacy one. A secret changed in the legacy store after its import therefore stays stale in
  the vault and is returned stale once unified reads are on. A legacy delete is not carried over either: the vault
  copy stays readable (`api/secrets.py`, the read at `:603-610`, the update at `:925-931`, the delete at `:1008-1012`).
  The legacy update and delete paths write only the legacy file, so the freeze does not end at the cutover. The
  importers have no reconciliation path for such a row; if a write slipped through, stop before the cutover and raise
  it as an issue rather than rerunning.

| Tool | Imports (source store to target vault) | Precondition | Entry function |
|------|----------------------------------------|--------------|----------------|
| [`json_secrets_importer.py`](../../autobot-backend/services/json_secrets_importer.py) | Legacy JSON file store (`secrets.json`, behind `api/secrets.py`) to the System vault. Rows carry no owner, so every row gets the fixed system owner. | The file's own key (`secrets.key`) builds the `Fernet`. | `import_json_secrets(session, *, secrets_path, fernet, root_key)` |
| [`legacy_secrets_migrator.py`](../../autobot-backend/services/legacy_secrets_migrator.py) | In place: legacy Fernet rows of the PostgreSQL `secrets` table to envelope crypto, same row id. `encrypted_value` is kept until a later cleanup. | Legacy `AUTOBOT_SECRETS_KEY` builds the `Fernet`. | `migrate_pg_legacy_secrets(session, *, fernet, root_key)` |
| [`llc_secrets_importer.py`](../../autobot-backend/services/llc_secrets_importer.py) | Active rows of the legacy `llc_secrets` table (per-company HKDF plus Fernet) to envelope rows owned by the company vault. Revoked rows are not imported. | `LLC_SECRET_MASTER_KEY` bytes as `master_key`. | `import_llc_secrets(session, *, master_key, root_key)` |
| [`sqlite_secrets_importer.py`](../../autobot-backend/services/sqlite_secrets_importer.py) | Legacy SQLite `secrets` table (`secrets.db`) to envelope rows owned by each creator's user vault. Rows whose `created_by` is missing or does not parse as a UUID are not imported and are listed in `failed`, never given an invented owner. The check is the UUID syntax only: a well-formed id that matches no user is imported, so reconcile the owner ids against the users table before the cutover. | The legacy service's own cipher builds the `Fernet`: `AUTOBOT_SECRETS_KEY` (or `security.secrets_key`) when set, otherwise the shared key file beside `secrets.db`, so take the key the legacy `SecretsService` actually initialised with rather than assuming the variable is set. The SQLite file path is `sqlite_path`. | `import_sqlite_secrets(session, *, sqlite_path, fernet, root_key, name_prefix=None)` |

Verification: the call shape and the expected report for each tool are the tests under
`autobot-backend/tests/migrations/` (`test_json_secrets_importer.py`, `test_legacy_secrets_migrator.py`,
`test_llc_secrets_importer.py`, `test_sqlite_secrets_importer.py`). After a run, confirm `failed` is empty, then
reconcile the counts against the rows each tool actually reads; the reports do not cover the whole source store:

- **JSON:** a `secrets_path` that does not exist is read as an empty source, not as an error (`_read_rows` returns
  `{}`), so a mistyped path yields `total` 0 and no `failed` rows. Verify that the file exists before importing.
  `total` is every entry of the file; reconcile it against `imported`, `skipped_existing` and `failed`.
- **SQLite:** only active rows (`is_active = 1`) that are not past `expires_at` are read, so `total` counts those;
  reconcile `total` against `imported`, `skipped_existing` and `failed`. Inactive and expired rows are outside the
  report. `name_prefix` limits a run to names that start with it; the approved run (`connector_vault_import`) passes
  `connector:`, so it copies connector credentials only. After that run the approval carries only the three counts ("added", "already in the vault", "failed"),
  not `total` and not the failed row ids or reasons (the latter can carry decrypt errors). Their sum is `total`, since
  every row read lands in exactly one of them. To see which rows still fail, call `import_sqlite_secrets` yourself in a
  maintenance step and read `report.failed`; the import is additive and idempotent, so that second run is safe. This
  list shows only rows that fail again: a row that fails during the approved run and imports on the second call
  appears in no report, and the approval keeps only its count.
- **LLC:** only rows with `revoked_at IS NULL` are read; reconcile `total` against `imported`, `skipped_existing` and
  `failed`. Revoked rows are outside the report.
- **PostgreSQL migrator:** the report has `total_legacy`, `migrated`, `failed` and `warnings`, and no skipped count.
  Capture the candidate set (rows with `encrypted_value` and no `sealed_value`) before the run: a committed run gives
  those rows a `sealed_value`, so a count taken afterwards is zero. Reconcile that snapshot against `total_legacy`,
  `migrated` and `failed`; read `warnings` separately, they do not count rows.
