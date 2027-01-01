# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Two packages may not claim one ``owns`` entry, and load order does not decide which of them has it (#23843).

An entry is compared within its kind, as the exact trimmed string. Only packages an operator has enabled take part.
"""

from __future__ import annotations

from typing import Collection, Dict, Iterable, List, Mapping, Set, Tuple

from .base import PluginManifest
from .package_order import plan_load_order, requirements

Claim = Tuple[str, str]  # (kind, entry)


def _claimed_entries(manifest: PluginManifest) -> Set[Claim]:
    return {(kind, entry) for kind, entries in manifest.owns for entry in entries}


def _holders(manifests: Iterable[PluginManifest]) -> Dict[Claim, Set[str]]:
    """The entries more than one of *manifests* claims, with who claims each."""
    holders: Dict[Claim, Set[str]] = {}
    for manifest in manifests:
        for claim in _claimed_entries(manifest):
            holders.setdefault(claim, set()).add(manifest.name)
    return {claim: names for claim, names in holders.items() if len(names) > 1}


def claimants(manifests: Iterable[PluginManifest]) -> Set[str]:
    """Who claims an entry that another package claims too; for anyone else no enable state needs reading."""
    return set().union(*_holders(manifests).values())


def _claim_reason(claim: Claim, others: Collection[str]) -> str:
    names = ", ".join(f"'{name}'" for name in sorted(others))
    return f"claims the {claim[0]} entry '{claim[1]}', also claimed by {names}"


def claim_holder(
    manifests: List[PluginManifest], name: str, enabled: Collection[str], invalid: Mapping[str, str]
) -> str | None:
    """Why *name* may not be enabled: an entry it claims belongs to an enabled package that is not refused."""
    ordered, _ = plan_load_order(manifests, invalid)
    pool = [m for m in ordered if m.name == name or m.name in enabled]
    for claim, holders in sorted(_holders(pool).items()):
        if name in holders:
            return _claim_reason(claim, holders - {name})
    return None


def _above(name: str, live: Mapping[str, PluginManifest]) -> Set[str]:
    """Everything *name* requires, however far up."""
    seen: Set[str] = set()
    waiting = [name]
    while waiting:
        for need in requirements(live[waiting.pop()]):
            if need in live and need not in seen:
                seen.add(need)
                waiting.append(need)
    return seen


def _waiting_cycle(live: Mapping[str, PluginManifest], holders: Mapping[Claim, Set[str]]) -> Set[str]:
    """The claimants that wait on themselves.

    One under no conflicted package waits for the packages its rivals are under. Every such one waits for another
    when no claim can be settled, so there is a cycle, and its members are the ones nothing else can decide.
    """
    conflicted = set().union(*holders.values())
    tops = {name for name in conflicted if not _above(name, live) & conflicted}
    waits: Dict[str, Set[str]] = {name: set() for name in tops}
    for names in holders.values():
        for top in names & tops:
            for rival in names - {top}:
                waits[top] |= _above(rival, live) & tops

    def reached(start: str) -> Set[str]:
        seen: Set[str] = set()
        waiting = [start]
        while waiting:
            for name in waits[waiting.pop()] - seen:
                seen.add(name)
                waiting.append(name)
        return seen

    return {name for name in tops if name in reached(name)}


def _settled(live: Mapping[str, PluginManifest]) -> Dict[str, str]:
    """The claimants to refuse now.

    A claimant under another conflicted package waits: it may fall with that package, and then knocks nobody out.
    When claims only wait on each other, the waiting cycle is refused and the rest are judged again.
    """
    holders = _holders(live.values())
    if not holders:
        return {}
    conflicted = set().union(*holders.values())
    now: Dict[str, str] = {}
    everyone: Dict[str, str] = {}
    for claim, names in sorted(holders.items()):
        clear = {name for name in names if not (_above(name, live) & conflicted) - names}
        for name in sorted(names):
            everyone.setdefault(name, _claim_reason(claim, names - {name}))
            if len(clear) > 1 and name in clear:
                now.setdefault(name, _claim_reason(claim, clear - {name}))
    # Without a cycle to refuse every claimant goes: a claim is never left with two holders.
    return now or {name: everyone[name] for name in sorted(_waiting_cycle(live, holders) or everyone)}


def claim_refusals(
    manifests: List[PluginManifest], enabled: Collection[str], invalid: Mapping[str, str]
) -> Dict[str, str]:
    """``{name: reason}`` for the enabled packages that claim one entry, and for those that need them.

    A package that is not enabled, is refused for another reason, or requires one that is either, takes no part.
    """
    ordered, _ = plan_load_order(manifests, invalid)
    live: Dict[str, PluginManifest] = {}
    for manifest in ordered:  # each after what it requires
        if manifest.name in enabled and set(requirements(manifest)) <= set(live):
            live[manifest.name] = manifest
    refused: Dict[str, str] = {}
    while found := _settled(live):
        refused.update(found)
        for name, manifest in list(live.items()):
            if need := next((n for n in requirements(manifest) if n in refused), None):
                refused.setdefault(name, f"needs '{need}', which is refused: {refused[need]}")
        live = {name: manifest for name, manifest in live.items() if name not in refused}
    return refused
