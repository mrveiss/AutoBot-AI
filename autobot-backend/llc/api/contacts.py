# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC company-scoped contact API routes (#13969).

Route group: /llc/contacts/{company_id}
  GET    /                  — list a company's contacts
  POST   /                  — create a contact
  GET    /{contact_id}      — get one contact
  PATCH  /{contact_id}      — update contact fields (creator, their managers, owner/admin or project grant)
  DELETE /{contact_id}      — permanently delete a contact and its PII

A contact is a human in a process (supplier, customer) with no account and
no login path — see ``llc/models/contact.py`` module docstring. These routes
never touch ``users``, sessions, or auth.

DELETE /{contact_id} delegates to ``ContactDirectoryService.delete`` (#14464
review), the same guard the shared-directory route ``/{company_id}/directory/
{contact_id}`` uses. The directory is installation-wide, so a delete here is
global — it must refuse while the contact still holds a role in *any*
company, not only this one, or a plain member of this company could
hard-delete someone another company still depends on.

Scoping: the {company_id} path parameter is checked against the caller's
``TenantContext.org_id`` via ``assert_company_access`` (#12238), the same
shared guard every other LLC router uses (companies.py, goals.py,
backlog.py, ...). This scopes the *view* to the requesting company — it is
not a security/tenant-isolation boundary between customers, since companies
inside one AutoBot installation are organisational units, not separate
tenants (umbrella #13935 owner correction).
"""

import re
import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.approval_four_eyes import requester_id
from autobot_shared.http_refusal import http_refusal
from autobot_shared.singleton_factory import lazy_singleton
from llc.deps import SESSION_DEP, assert_company_access
from user_management.services import TenantContext

from ..models.sprint import LLCProject
from ..services.authz import GRANTING_ROLES, NotAuthorisedError, membership_role
from ..services.card_authz import CardAccess, CardEditRefused, CardRef, is_creator, lock_card_rights, may_edit_card
from ..services.contact import ContactService
from ..services.contact_directory import ContactDirectoryService, ContactInUseError
from ..services.delete_guard import keep_company
from ..services.project_scope import holds_capability
from ..services.reporting_line import Holder
from ._common import acting_user_id, actor_id, bad_request, forbidden

router = APIRouter(prefix="/contacts", tags=["llc-contacts"])

_get_svc = lazy_singleton(ContactService)
_get_directory = lazy_singleton(ContactDirectoryService)

# Conservative allow-list — digits, leading +, spaces, and the punctuation a
# phone number legitimately contains. Never free text: a contact's phone
# field must not become a place to smuggle arbitrary strings.
_PHONE_PATTERN = re.compile(r"^\+?[0-9()\-.\s]{3,64}$")
_NOTES_MAX_LENGTH = 2000


def _svc() -> ContactService:
    return _get_svc()


def _strip_full_name(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("full_name must not be blank")
    return stripped


# ------------------------------------------------------------------ Schemas


class ContactCreate(BaseModel):
    # An unknown field is refused, so a body cannot name a card's creator (#15764).
    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(..., min_length=1, max_length=255)
    email: Optional[EmailStr] = Field(None, max_length=320)
    phone: Optional[str] = Field(None, pattern=_PHONE_PATTERN.pattern, max_length=64)
    role_title: Optional[str] = Field(None, max_length=255)
    notes: Optional[str] = Field(None, max_length=_NOTES_MAX_LENGTH)

    #: The project the card belongs to; needs an owner, an admin or a contact grant on that project (#15767).
    project_id: Optional[uuid.UUID] = None

    _strip_full_name = field_validator("full_name")(_strip_full_name)


class ContactUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: Optional[str] = Field(None, min_length=1, max_length=255)
    email: Optional[EmailStr] = Field(None, max_length=320)
    phone: Optional[str] = Field(None, pattern=_PHONE_PATTERN.pattern, max_length=64)
    role_title: Optional[str] = Field(None, max_length=255)
    notes: Optional[str] = Field(None, max_length=_NOTES_MAX_LENGTH)

    _strip_full_name = field_validator("full_name")(lambda v: _strip_full_name(v) if v is not None else v)


class ContactResponse(BaseModel):
    id: uuid.UUID
    company_id: uuid.UUID
    full_name: str
    email: Optional[str]
    phone: Optional[str]
    role_title: Optional[str]
    notes: Optional[str]
    created_by_user_id: Optional[uuid.UUID]
    created_by_agent_id: Optional[uuid.UUID]
    #: Whether the signed-in user made this card.
    is_creator: bool = False
    project_id: Optional[uuid.UUID] = None
    #: Whether the signed-in user may edit this card now (#15765). The write checks again.
    can_edit: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


def _response(contact: object, current_user: dict, company_id: Optional[uuid.UUID]) -> ContactResponse:
    """One contact as read by *current_user* from *company_id*.

    The creator is shown to the card's own company only: a read that spans companies (None), or another company's
    card, carries none.
    """
    response = ContactResponse.model_validate(contact)
    if response.company_id != company_id:
        response.created_by_user_id = response.created_by_agent_id = response.project_id = None
        return response
    actor = requester_id(acting_user_id(current_user))
    response.is_creator = is_creator(response.created_by_user_id, actor)
    return response


def _card(contact: object) -> CardRef:
    """The check's view of a contact."""
    creator = contact.created_by_user_id
    return CardRef(
        entity_type="contact",
        company_id=contact.company_id,
        created_by=None if creator is None else Holder(type="user", id=creator),
        project_id=contact.project_id,
    )


async def _responses(
    session: AsyncSession, contacts: list, current_user: dict, ctx: TenantContext, company_id: uuid.UUID
) -> List[ContactResponse]:
    """Contacts as read from *company_id*, each saying whether the caller may edit it."""
    actor = requester_id(acting_user_id(current_user))
    access = CardAccess(company_id, actor, platform_admin=ctx.is_platform_admin)
    responses = [_response(contact, current_user, company_id) for contact in contacts]
    for response in responses:
        if response.company_id == company_id:
            response.can_edit = (await access.decide(session, _card(response))).allowed
    return responses


async def _require_filing_right(
    session: AsyncSession, company_id: uuid.UUID, project_id: uuid.UUID, current_user: dict, ctx: TenantContext
) -> None:
    """A new card may go into a project for an owner, an admin or a holder of that project's contact grant."""
    actor = actor_id(current_user)
    await lock_card_rights(session, company_id, actor)
    # By the company in the path, not the caller's own organisation: a platform admin files anywhere.
    in_company = select(LLCProject.id).where(LLCProject.id == project_id, LLCProject.company_id == company_id)
    if (await session.execute(in_company)).first() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    if ctx.is_platform_admin or await membership_role(session, company_id, actor, for_update=False) in GRANTING_ROLES:
        return
    holder = Holder(type="user", id=actor)
    if not await holds_capability(session, company_id, holder, project_id, "contact.write"):
        raise forbidden(CardEditRefused("no contact grant on the project"))


# ------------------------------------------------------------------ Routes


class ContactMergeRequest(BaseModel):
    """Which duplicate folds into which survivor. Both named explicitly."""

    keep_id: uuid.UUID
    merge_id: uuid.UUID


# NOTE ON ROUTE ORDER: every path below is declared BEFORE "/{company_id}".
# That parameter is a `uuid.UUID`, so "directory" would be parsed as one and
# rejected with a 422 rather than falling through — a literal segment placed
# after a typed catch-all is unreachable, and the failure looks like a broken
# endpoint rather than a routing mistake.


@router.get("/directory", response_model=List[ContactResponse])
async def list_directory(
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    _ctx: TenantContext = Depends(require_org_context),
) -> List[ContactResponse]:
    """The shared people directory (#13998).

    Company OS companies are departments of one real company, and people belong
    to the business rather than to a department — so this takes no company id.
    Authentication is still required; a shared directory is not a public one.
    """
    contacts = await _get_directory().list_directory(session)
    return [_response(c, _current_user, None) for c in contacts]


@router.get("/directory/duplicates", response_model=List[List[uuid.UUID]])
async def list_duplicate_candidates(
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    _ctx: TenantContext = Depends(require_org_context),
) -> List[List[uuid.UUID]]:
    """Groups of contacts sharing a mailbox — suggestions for a human to review.

    Ids only, and nothing is changed: two people can legitimately share
    ``info@supplier``, so merging is always an explicit act (see below).
    """
    return await _get_directory().find_duplicate_candidates(session)


@router.post("/{company_id}/merge", response_model=ContactResponse)
async def merge_contacts(
    company_id: uuid.UUID,
    body: ContactMergeRequest,
    session: AsyncSession = SESSION_DEP,
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ContactResponse:
    """Fold one contact into another, moving its role tenures.

    Company-scoped because the *authority* to merge is a department admin's,
    even though the directory itself is shared.
    """
    assert_company_access(ctx, company_id)
    try:
        survivor = await _get_directory().merge(
            session,
            company_id=company_id,
            keep_id=body.keep_id,
            merge_id=body.merge_id,
            actor_user_id=actor_id(current_user),
        )
    except NotAuthorisedError as exc:
        raise forbidden(exc) from exc
    except ValueError as exc:
        raise bad_request(exc) from exc
    await session.commit()
    return (await _responses(session, [survivor], current_user, ctx, company_id))[0]


async def _delete_via_directory(
    *,
    company_id: uuid.UUID,
    contact_id: uuid.UUID,
    session: AsyncSession,
    current_user: dict,
) -> None:
    """Shared body for both delete routes (#14464 review — one guard, two doors).

    ``ContactDirectoryService.delete`` is the only path that consults
    ``companies_for_contact`` and refuses while a role is held anywhere — so
    every route that deletes a contact must call it rather than
    ``ContactService.delete``, which only ever knew about one company.
    """
    try:
        deleted = await _get_directory().delete(
            session,
            company_id=company_id,
            contact_id=contact_id,
            actor_user_id=actor_id(current_user),
        )
    except ContactInUseError as exc:
        refusal = http_refusal(status.HTTP_409_CONFLICT, exc, scope="contacts.delete_contact")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": refusal.detail, "company_ids": [str(c) for c in exc.company_ids]},
        ) from None
    except NotAuthorisedError as exc:
        raise forbidden(exc) from exc
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found")
    await session.commit()


@router.delete("/{company_id}/directory/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_from_directory(
    company_id: uuid.UUID,
    contact_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> None:
    """Remove a person from the shared directory.

    409, not 400, when they still hold a role: the request is valid and the
    caller is authorised — the obstacle is state elsewhere, and the response
    names which departments still depend on them.
    """
    assert_company_access(ctx, company_id)
    await _delete_via_directory(
        company_id=company_id,
        contact_id=contact_id,
        session=session,
        current_user=current_user,
    )


class DepartmentContacts(BaseModel):
    """A department's people, split by whether a role explains their presence."""

    with_role: List[ContactResponse]
    unassigned: List[ContactResponse]


@router.get("/{company_id}/involved", response_model=DepartmentContacts)
async def list_involved_contacts(
    company_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> DepartmentContacts:
    """Contacts on this department's org chart (#13998).

    Two groups rather than one list: people whose presence a role explains, and
    people carrying the legacy per-company stamp with no role yet. Merging them
    would assert involvement nobody recorded; hiding the second group would make
    people vanish from a department already using them.
    """
    assert_company_access(ctx, company_id)
    groups = await _get_directory().list_for_department(session, company_id)
    return DepartmentContacts(
        with_role=await _responses(session, groups["with_role"], _current_user, ctx, company_id),
        unassigned=await _responses(session, groups["unassigned"], _current_user, ctx, company_id),
    )


@router.get("/{company_id}", response_model=List[ContactResponse])
async def list_contacts(
    company_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[ContactResponse]:
    assert_company_access(ctx, company_id)
    contacts = await _svc().list_by_company(session, company_id)
    return await _responses(session, contacts, _current_user, ctx, company_id)


@router.post("/{company_id}", response_model=ContactResponse, status_code=status.HTTP_201_CREATED)
async def create_contact(
    company_id: uuid.UUID,
    body: ContactCreate,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ContactResponse:
    assert_company_access(ctx, company_id)
    await keep_company(session, company_id)
    if body.project_id is not None:
        await _require_filing_right(session, company_id, body.project_id, _current_user, ctx)
    contact = await _svc().create(
        session,
        company_id,
        body.full_name,
        email=body.email,
        phone=body.phone,
        role_title=body.role_title,
        notes=body.notes,
        actor=actor_id(_current_user),
        project_id=body.project_id,
    )
    await session.commit()
    return (await _responses(session, [contact], _current_user, ctx, company_id))[0]


@router.get("/{company_id}/{contact_id}", response_model=ContactResponse)
async def get_contact(
    company_id: uuid.UUID,
    contact_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ContactResponse:
    assert_company_access(ctx, company_id)
    contact = await _svc().get(session, company_id, contact_id)
    if contact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found")
    return (await _responses(session, [contact], _current_user, ctx, company_id))[0]


@router.patch("/{company_id}/{contact_id}", response_model=ContactResponse)
async def update_contact(
    company_id: uuid.UUID,
    contact_id: uuid.UUID,
    body: ContactUpdate,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ContactResponse:
    """The creator, their managers, an owner or admin, or a project grant (``may_edit_card``)."""
    assert_company_access(ctx, company_id)
    actor = actor_id(_current_user)
    await lock_card_rights(session, company_id, actor)
    contact = await _svc().get(session, company_id, contact_id)
    if contact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found")
    decision = await may_edit_card(session, company_id, actor, _card(contact), platform_admin=ctx.is_platform_admin)
    if not decision.allowed:
        raise forbidden(CardEditRefused(decision.reason))
    updates = body.model_dump(exclude_unset=True)
    contact = await _svc().update(session, company_id, contact_id, actor=actor, **updates)
    if contact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found")
    await session.commit()
    return (await _responses(session, [contact], _current_user, ctx, company_id))[0]


@router.delete("/{company_id}/{contact_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_contact(
    company_id: uuid.UUID,
    contact_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> None:
    """Permanently delete the contact — its PII no longer exists at rest afterward.

    Delegates to :meth:`ContactDirectoryService.delete` (#14464 review) rather
    than ``ContactService.delete``. The directory is shared across companies, so
    a delete here is global — routing it through the same guard as
    ``/{company_id}/directory/{contact_id}`` is what stops a plain member of the
    contact's legacy company from hard-deleting someone who still holds a role
    (and therefore permissions) in a company they were never a member of.
    """
    assert_company_access(ctx, company_id)
    await _delete_via_directory(
        company_id=company_id,
        contact_id=contact_id,
        session=session,
        current_user=current_user,
    )
