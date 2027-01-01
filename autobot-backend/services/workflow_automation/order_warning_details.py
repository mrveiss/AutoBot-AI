# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The dependencies a plan's approver is told were not understood, as codes and values (#24553).

A task is named by its step's number where it is a shown step and by its name
where it is not; the planner's own task numbers never reach the wire. The list
is bounded here, since every step and its approval repeat it.
"""

from typing import Any, Dict, List

from type_defs.common import Metadata

# The most entries one list carries; what is left out is counted in ``more``.
MAX_ORDER_DETAILS = 10
_NAME_SHOWN = 40


def _bounded(listed: Metadata, total: int, shown: int) -> Metadata:
    return {**listed, "more": total - shown} if total > shown else listed


def _name(actions: Dict[str, str], task_id: str) -> str:
    """The task's name as the model wrote it, which may be no text at all."""
    return str(actions[task_id] or "")[:_NAME_SHOWN]


def _detail(entry: Dict[str, Any], numbers: Dict[str, int], actions: Dict[str, str]) -> Metadata:
    if entry["code"] == "cycle":
        shown = entry["task_ids"][:MAX_ORDER_DETAILS]
        cycle = {
            "code": "cycle",
            "steps": [numbers[t] for t in shown if t in numbers],
            "names": [_name(actions, t) for t in shown if t not in numbers],
        }
        return _bounded(cycle, len(entry["task_ids"]), len(shown))
    task_id = entry["task_id"]
    place = {"step": numbers[task_id]} if task_id in numbers else {"name": _name(actions, task_id)}
    return {"code": entry["code"], **place, "reference": entry["reference"]}


def dependency_warning(
    coded: List[Dict[str, Any]], total: int, numbers: Dict[str, int], actions: Dict[str, str]
) -> Metadata:
    """The warning for *total* unread dependencies, of which *coded* carry codes.

    *numbers* is each shown step's number and *actions* each task's name, both by task id.
    """
    details = [_detail(entry, numbers, actions) for entry in coded[:MAX_ORDER_DETAILS]]
    return _bounded({"code": "dependencies_not_understood", "details": details}, total, len(details))
