# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which local account an SSO identity may sign in as (#18338).

Two rules, applied by ``SSOService._find_or_provision_user`` before any token is minted:

- **Eligibility.** The account must pass ``login_refusal``, the same rule password
  login applies (active, not deleted). There is one rule, not an SSO copy of it.
- **Linking an existing account by email.** An identity with no SSO link whose email
  matches an existing account is linked to it ONLY when all of these hold:
  the provider opts in (``config["link_existing_by_verified_email"] is True``), the
  identity provider asserted the email as verified (OIDC ``email_verified``), the
  account is not a platform admin, and -- for a provider bound to an organization --
  the account belongs to that same organization. Otherwise the login is refused and the account
  has to be linked explicitly. SAML and LDAP assert no verification claim, so they
  never link by email.

Before #18322 every SSO path raised before minting, so these rules close paths that
had never issued a token; no working login is taken away.
"""

from typing import Any

from autobot_shared.user_management.login_eligibility import login_refusal
from autobot_shared.user_management.schemas.user import refuse_reserved_username
from autobot_shared.user_management.user_limit import refuse_beyond_user_limit
from autobot_shared.user_management.user_service_errors import ReservedUsernameError, UserLimitError

#: Provider ``config`` key that opts in to linking an existing account by verified email.
LINK_POLICY_KEY = "link_existing_by_verified_email"


def asserted_email_verified(claims: dict[str, Any]) -> bool:
    """Whether OIDC *claims* assert the email as verified (``true``, or the string ``"true"``)."""
    value = claims.get("email_verified")
    return value is True or (isinstance(value, str) and value.lower() == "true")


def account_refusal(user: Any) -> str | None:
    """Why *user* may not be signed in to, or None. The password-login rule, reused."""
    return login_refusal(user)


def reserved_username_refusal(user_data: dict[str, Any]) -> str | None:
    """Why the IdP's username may not name a new account, or None: the one shared reserved-name rule (#22420)."""
    try:
        refuse_reserved_username(user_data["username"])
    except ReservedUsernameError as exc:
        return str(exc)
    return None


async def new_account_refusal(session: Any, user_model: Any, org_id: Any, user_data: dict[str, Any]) -> str | None:
    """Why no account may be made for this identity, or None: a reserved name, or no free place (#24104)."""
    if reason := reserved_username_refusal(user_data):
        return reason
    try:
        await refuse_beyond_user_limit(session, user_model, org_id)
    except UserLimitError as exc:
        return str(exc)
    return None


def ambiguous_email_refusal(matches: Any) -> str | None:
    """Why an email match may not be used, or None: several accounts differing only in case share it."""
    if len(matches) > 1:
        return "ambiguous email: more than one account matches it"
    return None


def email_link_refusal(provider: Any, user_data: dict[str, Any], existing: Any) -> str | None:
    """Why an unlinked identity may not be linked to *existing* by email, or None."""
    if existing.is_platform_admin:
        return "an SSO identity is never linked to a platform admin by email"
    provider_org = getattr(provider, "org_id", None)
    if provider_org is not None and getattr(existing, "org_id", None) != provider_org:
        return "the account with this email belongs to another organization"
    if (provider.config or {}).get(LINK_POLICY_KEY) is not True:
        return "an account with this email exists; it must be linked explicitly"
    if user_data.get("email_verified") is not True:
        return "the identity provider did not assert the email as verified"
    return account_refusal(existing)
