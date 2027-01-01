# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Peer listings read every record with one MGET (#24525)."""

import json
from unittest.mock import MagicMock

from a2a.trust_score import TrustScoreManager


def test_listing_legacy_peers_uses_one_mget(tmp_path):
    redis = MagicMock()
    redis.scan_iter.return_value = ["k1", "k2"]
    redis.mget.return_value = [json.dumps({"peer_id": "b"}), json.dumps({"peer_id": "a"})]
    manager = TrustScoreManager(sqlite_path=tmp_path / "audit.db")
    manager._redis = lambda: redis

    assert [row["peer_id"] for row in manager.list_legacy_peers()] == ["a", "b"]
    assert manager.list_peers() == []  # these records are not TrustRecords

    assert redis.mget.call_count == 2
    redis.get.assert_not_called()
