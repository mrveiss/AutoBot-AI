# REVIEW.md: rules for the automatic second reviewer

Pilot reviewer ([#23132](https://github.com/mrveiss/AutoBot-AI/issues/23132)). Your approval does not count toward merge; the `autobot-dev-skills:reviewer` sign-off stays the gate.

## 1. Disclosure first (this repository is PUBLIC)
- Never quote internal hostnames, IP addresses, internal filesystem paths, tokens, credentials or secrets in a comment.
- Refer to a node by role, e.g. "the backend node".
- If a diff contains such a value, report it as a finding without repeating the value.

## 2. Read these
- [`CLAUDE.md`](CLAUDE.md)
- [`docs/developer/CLAUDE_REVIEW.md`](docs/developer/CLAUDE_REVIEW.md#self-review-before-pushing-known-self-inflicted-patterns): known self-inflicted patterns
- [`docs/developer/THREAT_MODEL.md`](docs/developer/THREAT_MODEL.md)
- [`docs/developer/REDACTION_BOUNDARY.md`](docs/developer/REDACTION_BOUNDARY.md)

## 3. Priorities, in order
1. Correctness.
2. Security: path validation, session ownership, secrets handling.
3. Regression and no-revert: a change must not undo a later fix on main.
4. Functions of 30 lines or fewer.
5. No hardcoded config, IPs, ports or TTLs. They come from SSOT config or env-backed module constants.
6. Reuse `autobot_shared/` and the SSOT instead of new helpers. Canonical imports:
   - Redis: `from autobot_shared.redis_client import get_redis_client`
   - Config: `from autobot_shared.ssot_config import config` (frontend: `getBackendUrl` from `@/config/ssot-config`)
   - Logging: `get_logger(__name__)` / `createLogger('Name')`; no `print()` or `console.*`
   - Encoding: always `encoding='utf-8'`
   - Persisted concepts: `from autobot_shared.store_authority import system_of_record`
7. No `_v2`, `_fix` or other variant-suffixed names.
8. Suggest deletion only with proof the code is dead. Unwired code is unfinished work to wire in, not debris.

## 4. Never suggest
- Commit trailers such as `Co-Authored-By`.
- Force-pushes.
- `--no-verify`.
- Bypassing hooks.
- Lowering a guard's floor, or allowlisting instead of fixing.

## 5. Comment shape
- One finding per comment.
- Each carries a severity, the `file:line`, and the concrete fix.
- Skip style nits that formatters own.
