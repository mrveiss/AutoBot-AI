# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Celery leaves the root logger to ``setup_logging()``, so the worker writes each record once (#17629)."""

from celery_app import celery_app


def test_celery_does_not_take_over_the_root_logger_or_stdout():
    assert celery_app.conf.worker_hijack_root_logger is False  # its own root handler was a second writer
    assert celery_app.conf.worker_redirect_stdouts is False  # a stdout log line came back as a WARNING
