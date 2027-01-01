# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Outbound approval + audit at the shared Gateway egress seam (#14067).

`Gateway.send_message` performed three checks — session exists, adapter exists,
size limit — and then handed the message to the adapter. Sending a message to a
real person on any of the ten channels is the one agent action that cannot be
undone, and it was the one action with no gate and no record.

The seam lives in `Gateway.send_message`, not in the adapters, so a newly added
adapter inherits it without per-adapter work — the same structural argument
#14028 makes for the inbound side.
"""

import logging
from unittest.mock import AsyncMock, patch

import pytest

from services.gateway.egress_governor import (
    EgressGovernor,
    EgressVerdict,
    RecipientKind,
    mask_email,
    reduced_recipient,
)
from services.gateway.ingest_governor import IngestVerdict
from services.gateway.types import GovernanceVerdict


@pytest.fixture
def governor():
    return EgressGovernor()


class TestDefaultPostureAllowsButAlwaysRecords:
    """Audit-only by default: a live sink, not a dormant switch."""

    @pytest.mark.asyncio
    async def test_a_send_is_allowed_when_approval_is_not_required(self, governor):
        verdict = await governor.evaluate(platform="slack", channel_id="c1", message_id="m1", require_approval=False)
        assert verdict.allowed is True

    @pytest.mark.asyncio
    async def test_an_allowed_send_is_still_recorded(self, governor):
        with patch("services.gateway.egress_governor.get_audit_logger") as mock_get:
            audit = AsyncMock()
            mock_get.return_value = audit
            await governor.evaluate(platform="slack", channel_id="c1", message_id="m1", require_approval=False)
        audit.log.assert_awaited_once()
        assert audit.log.await_args.kwargs["operation"] == "gateway.egress"
        assert audit.log.await_args.kwargs["result"] == "success"

    @pytest.mark.asyncio
    async def test_the_record_names_the_platform_and_channel(self, governor):
        with patch("services.gateway.egress_governor.get_audit_logger") as mock_get:
            audit = AsyncMock()
            mock_get.return_value = audit
            await governor.evaluate(platform="discord", channel_id="c9", message_id="m1", require_approval=False)
        resource = audit.log.await_args.kwargs["resource"]
        assert "discord" in resource and "c9" in resource

    @pytest.mark.asyncio
    async def test_a_broken_audit_sink_does_not_block_the_send(self, governor):
        """Recording is not the gate. Losing the record must not lose the message."""
        with patch("services.gateway.egress_governor.get_audit_logger", side_effect=RuntimeError("redis down")):
            verdict = await governor.evaluate(
                platform="slack", channel_id="c1", message_id="m1", require_approval=False
            )
        assert verdict.allowed is True


class TestApprovalRequiredFailsClosed:
    @pytest.mark.asyncio
    async def test_no_registered_approver_denies_rather_than_allows(self, governor):
        """The direction that matters. An unreachable approver is not consent."""
        verdict = await governor.evaluate(platform="slack", channel_id="c1", message_id="m1", require_approval=True)
        assert verdict.allowed is False
        assert "approver" in verdict.reason.lower()

    @pytest.mark.asyncio
    async def test_an_approver_that_denies_blocks_the_send(self, governor):
        governor.register_approver("slack", AsyncMock(return_value=False))
        verdict = await governor.evaluate(platform="slack", channel_id="c1", message_id="m1", require_approval=True)
        assert verdict.allowed is False

    @pytest.mark.asyncio
    async def test_an_approver_that_allows_permits_the_send(self, governor):
        governor.register_approver("slack", AsyncMock(return_value=True))
        verdict = await governor.evaluate(platform="slack", channel_id="c1", message_id="m1", require_approval=True)
        assert verdict.allowed is True

    @pytest.mark.asyncio
    async def test_an_approver_that_raises_denies_rather_than_allows(self, governor):
        governor.register_approver("slack", AsyncMock(side_effect=RuntimeError("gone")))
        verdict = await governor.evaluate(platform="slack", channel_id="c1", message_id="m1", require_approval=True)
        assert verdict.allowed is False

    @pytest.mark.asyncio
    async def test_an_approver_exception_reaches_the_audit_sink_but_not_the_verdicts_safe_reason(self, governor):
        """#14539: an approver's exception can carry a credential file path or an
        internal hostname. The audit record needs the real cause; a caller
        reading `safe_reason` must never see it."""
        exception_text = (
            "auth rejected for host internal-db-01.svc.cluster.local using key file /etc/autobot/approver.pem"
        )
        governor.register_approver("slack", AsyncMock(side_effect=RuntimeError(exception_text)))

        with patch("services.gateway.egress_governor.get_audit_logger") as mock_get:
            audit = AsyncMock()
            mock_get.return_value = audit
            verdict = await governor.evaluate(platform="slack", channel_id="c1", message_id="m1", require_approval=True)

        assert verdict.allowed is False
        assert exception_text not in verdict.safe_reason
        assert exception_text in verdict.reason
        assert exception_text in audit.log.await_args.kwargs["details"]["reason"]

    @pytest.mark.asyncio
    async def test_an_approver_registered_for_another_platform_does_not_apply(self, governor):
        governor.register_approver("discord", AsyncMock(return_value=True))
        verdict = await governor.evaluate(platform="slack", channel_id="c1", message_id="m1", require_approval=True)
        assert verdict.allowed is False

    @pytest.mark.asyncio
    async def test_a_denial_is_recorded_as_a_denial(self, governor):
        governor.register_approver("slack", AsyncMock(return_value=False))
        with patch("services.gateway.egress_governor.get_audit_logger") as mock_get:
            audit = AsyncMock()
            mock_get.return_value = audit
            await governor.evaluate(platform="slack", channel_id="c1", message_id="m1", require_approval=True)
        assert audit.log.await_args.kwargs["result"] == "denied"

    @pytest.mark.asyncio
    async def test_the_verdict_names_the_rule_that_decided(self, governor):
        """`reason` and `rule` make the audit trail a by-product of the decision."""
        verdict = await governor.evaluate(platform="slack", channel_id="c1", message_id="m1", require_approval=True)
        assert verdict.rule


class TestVerdictShape:
    def test_a_verdict_is_immutable(self):
        verdict = EgressVerdict(allowed=True)
        with pytest.raises(Exception):
            verdict.allowed = False

    def test_ingest_and_egress_share_one_canonical_governance_type(self):
        """#14905: both stages return the SAME type, not two shapes kept in sync by hand."""
        assert EgressVerdict is GovernanceVerdict
        assert IngestVerdict is GovernanceVerdict
        assert IngestVerdict is EgressVerdict

    def test_ingest_verdict_carries_the_fields_egress_added(self):
        """The fork #14905 closed: ingest gets rule/safe_reason for free now."""
        verdict = IngestVerdict(allowed=False, reason="duplicate", rule="duplicate")
        assert verdict.rule == "duplicate"
        assert verdict.safe_reason == "duplicate"  # defaults to reason, same as EgressVerdict


class TestMaskEmail:
    """#21867: mask_email parses via email.utils.getaddresses."""

    def test_bare_address_masks_local_part(self):
        assert mask_email("alice@example.com") == "a***@example.com"

    def test_named_address_masks_only_the_address(self):
        assert mask_email("Alice <alice@example.com>") == "a***@example.com"

    def test_list_masks_first_and_counts_the_rest(self):
        assert mask_email("a@x.com, b@y.com, c@z.com") == "a***@x.com+2"

    @pytest.mark.parametrize("value", ["", None, "no address here", "<>"])
    def test_no_address_is_none_marker(self, value):
        assert mask_email(value) == "<none>"

    def test_empty_local_part_is_fully_masked(self):
        assert mask_email("@example.com") == "***@example.com"

    @pytest.mark.parametrize("value", ["@@", "<<a@b", 'x"y@', "a@b,,;,c"])
    def test_malformed_input_does_not_raise(self, value):
        assert isinstance(mask_email(value), str)


class TestTheGateDecidesWhatIsRecorded:
    """#14901: a seam names the kind of its recipient, and the gate reduces it."""

    @pytest.mark.parametrize(
        "kind, recipient, shown",
        [
            (RecipientKind.OPAQUE, "C0123456", "C0123456"),
            (RecipientKind.OPAQUE, "", "<none>"),
            (RecipientKind.PHONE, "+15551234567", "***4567"),
            (RecipientKind.PHONE, "", "<none>"),
            (RecipientKind.EMAIL, "alice@example.com, bob@example.com", "a***@example.com+1"),
            (RecipientKind.EMAIL, "", "<none>"),
            (RecipientKind.URL, "https://hooks.example.invalid/secret-token", "hooks.example.invalid"),
            (RecipientKind.URL, "https://[broken/secret-token", "unknown"),
            (RecipientKind.URL, "", "<none>"),
        ],
    )
    def test_each_kind_is_reduced_its_own_way(self, kind, recipient, shown):
        assert reduced_recipient(recipient, kind) == shown

    def test_every_kind_has_a_rule(self):
        for kind in RecipientKind:
            assert isinstance(reduced_recipient("someone@example.com", kind), str)

    @pytest.mark.asyncio
    async def test_a_new_seam_is_governed_recorded_and_reduced(self, governor, caplog):
        """A seam nobody has written yet: it calls the gate and sends only when allowed."""
        sent = []

        async def new_seam(number):
            verdict = await governor.gate(
                platform="sms", recipient=number, kind=RecipientKind.PHONE, what="SMS send", require_approval=True
            )
            if not verdict.allowed:
                return governor.denial_payload(verdict)
            sent.append(number)
            return {"ok": True}

        audit = AsyncMock()
        with caplog.at_level(logging.WARNING):
            with patch("services.gateway.egress_governor.get_audit_logger", return_value=audit):
                refused = await new_seam("+15551234567")
                governor.register_approver("sms", AsyncMock(return_value=True))
                allowed = await new_seam("+15551234567")

        assert (refused["error"], allowed, sent) == ("egress_denied", {"ok": True}, ["+15551234567"])
        assert [c.kwargs["result"] for c in audit.log.await_args_list] == ["denied", "success"]
        assert {c.kwargs["resource"] for c in audit.log.await_args_list} == {"sms:***4567"}
        assert "SMS send to ***4567 blocked" in caplog.text and "5551234567" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_recipient_cannot_start_a_log_line_of_its_own(self, governor, caplog):
        """A channel id is recorded whole and comes from the caller's request."""
        with caplog.at_level(logging.WARNING):
            with patch("services.gateway.egress_governor.get_audit_logger", return_value=AsyncMock()):
                await governor.gate(
                    platform="slack",
                    recipient="C1\nWARNING made up",
                    kind=RecipientKind.OPAQUE,
                    what="slack send",
                    require_approval=True,
                )
        assert "slack send to C1" in caplog.text and "C1\n" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_seam_that_does_not_name_the_kind_cannot_send(self, governor):
        with pytest.raises(TypeError):
            await governor.gate(platform="sms", recipient="+15551234567", what="SMS send")
