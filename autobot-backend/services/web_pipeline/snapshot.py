# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Accessibility Snapshot — captures and queries the accessibility tree of a Playwright page.

The accessibility tree is a structured representation of the page that screen readers
and assistive technology use.  It provides a robust, DOM-independent way to locate
interactive elements and verify page state without relying on fragile CSS selectors.

Issue #1967 — Web Pipeline Engine Phase 1.
"""

from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from services.web_pipeline.aria_outline import AccessibilityNode, parse_aria_outline

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Type alias
# ---------------------------------------------------------------------------

AccessibilityTree = AccessibilityNode | None

# ---------------------------------------------------------------------------
# Snapshot class
# ---------------------------------------------------------------------------

# Issue #11537: ARIA roles considered "interactive" for indexed element
# numbering — the accessibility-tree analogue of the DOM-role allowlist used
# by autobot-browser-worker/element-index.js for the chat tool's live page.
INTERACTIVE_ROLES = frozenset(
    {
        "button",
        "link",
        "textbox",
        "searchbox",
        "checkbox",
        "radio",
        "combobox",
        "listbox",
        "menuitem",
        "menuitemcheckbox",
        "menuitemradio",
        "switch",
        "slider",
        "spinbutton",
        "tab",
    }
)


class AccessibilitySnapshot:
    """Captures and queries the accessibility tree of a Playwright page.

    Usage::

        snap = AccessibilitySnapshot()
        tree = await snap.capture(page)
        text = snap.to_text(tree)
        buttons = snap.find_by_role(tree, "button")
        submit = snap.find_by_name(tree, "Submit")

    Issue #1967 — Web Pipeline Engine Phase 1.
    """

    # ------------------------------------------------------------------
    # Capture
    # ------------------------------------------------------------------

    async def capture(self, page: Any) -> AccessibilityTree:
        """Capture the accessibility tree from a Playwright page.

        Args:
            page: A Playwright async ``Page``.

        Returns:
            A ``WebArea`` root :class:`AccessibilityNode` named after the page
            title (no children for a blank page), or ``None`` only when the
            capture failed: the browser call raised, or the outline held a line
            the parser cannot read. A partial tree is never returned.
        """
        try:
            outline = await page.aria_snapshot()
            root = parse_aria_outline(outline, name=await page.title())
        except Exception as exc:
            logger.error("AccessibilitySnapshot.capture failed: %s: %s", type(exc).__name__, exc)
            return None

        logger.info(
            "AccessibilitySnapshot captured tree: name=%r children=%d",
            root.name,
            len(root.children),
        )
        return root

    # ------------------------------------------------------------------
    # Text rendering
    # ------------------------------------------------------------------

    def to_text(self, tree: AccessibilityTree, indent: int = 0) -> str:
        """Render the accessibility tree as an indented plain-text string.

        Useful for debugging and LLM consumption.

        Args:
            tree: Root node returned by :meth:`capture`.
            indent: Current indentation level (used in recursive calls).

        Returns:
            Multi-line string, or an empty string for a ``None`` tree.
        """
        if tree is None:
            return ""
        lines = self._node_to_lines(tree, indent)
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Indexed interactive elements (#11537)
    # ------------------------------------------------------------------

    def index_interactive(self, tree: AccessibilityTree) -> List[Dict[str, Any]]:
        """Assign a stable, document-order index to every interactive node.

        Mirrors the numbered-element pattern used by the chat tool's live
        browser worker (autobot-browser-worker/element-index.js) — the
        OpenManus fix for LLM selector-guessing — for the accessibility-tree
        snapshots captured by this class (research-browser sessions).

        Args:
            tree: Root node returned by :meth:`capture`.

        Returns:
            List of ``{"index": int, "role": str, "name": str}`` dicts in
            document order; empty when *tree* is ``None`` or has no
            interactive nodes.
        """
        if tree is None:
            return []
        nodes: List[AccessibilityNode] = []
        self._collect(tree, lambda n: n.role.lower() in INTERACTIVE_ROLES, nodes)
        return [{"index": i, "role": n.role, "name": n.name} for i, n in enumerate(nodes)]

    def to_indexed_text(self, tree: AccessibilityTree) -> str:
        """Render the numbered interactive-element menu as plain text for LLM consumption.

        Args:
            tree: Root node returned by :meth:`capture`.

        Returns:
            One ``[index] role "name"`` line per interactive element, or an
            empty string when there are none.
        """
        elements = self.index_interactive(tree)
        if not elements:
            return ""
        lines = []
        for el in elements:
            prefix = f'[{el["index"]}] {el["role"]}'
            lines.append(f'{prefix} "{el["name"]}"' if el["name"] else prefix)
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Search helpers
    # ------------------------------------------------------------------

    def find_by_role(self, tree: AccessibilityTree, role: str) -> List[AccessibilityNode]:
        """Return all nodes whose ``role`` matches (case-insensitive).

        Args:
            tree: Root node to search from.
            role: ARIA role string, e.g. ``"button"``, ``"textbox"``.

        Returns:
            Flat list of matching nodes in document order.
        """
        if tree is None:
            return []
        results: List[AccessibilityNode] = []
        self._collect(tree, lambda n: n.role.lower() == role.lower(), results)
        return results

    def find_by_name(self, tree: AccessibilityTree, name: str) -> List[AccessibilityNode]:
        """Return all nodes whose accessible ``name`` contains *name* (case-insensitive).

        Args:
            tree: Root node to search from.
            name: Substring to search for in the node's ``name`` field.

        Returns:
            Flat list of matching nodes in document order.
        """
        if tree is None:
            return []
        results: List[AccessibilityNode] = []
        self._collect(tree, lambda n: name.lower() in n.name.lower(), results)
        return results

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _node_to_lines(self, node: AccessibilityNode, indent: int) -> List[str]:
        """Render a single node and its subtree as indented text lines.

        Ref: Issue #1967.
        """
        prefix = "  " * indent
        parts = [f"{node.role}"]
        if node.name:
            parts.append(f'"{node.name}"')
        if node.value is not None:
            parts.append(f"value={node.value!r}")
        if node.checked is not None:
            parts.append(f"checked={node.checked}")
        if node.disabled:
            parts.append("disabled")
        lines = [prefix + " ".join(parts)]
        for child in node.children:
            lines.extend(self._node_to_lines(child, indent + 1))
        return lines

    def _collect(
        self,
        node: AccessibilityNode,
        predicate: Any,
        results: List[AccessibilityNode],
    ) -> None:
        """Depth-first traversal collecting nodes that satisfy *predicate*.

        Ref: Issue #1967.
        """
        if predicate(node):
            results.append(node)
        for child in node.children:
            self._collect(child, predicate, results)
