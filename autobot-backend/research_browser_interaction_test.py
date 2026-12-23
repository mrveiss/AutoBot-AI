# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The in-page detection script moved out of research_browser_manager unchanged in behaviour (#23522)."""

from __future__ import annotations

import re

from research_browser_interaction import (
    CAPTCHA_SELECTORS,
    JS_INTERACTION_DETECTION,
    is_captcha_interaction,
)

# Verbatim copy of ``_JS_INTERACTION_DETECTION`` as it stood on main before the move.
_OLD_DETECTION = """
// Detect common CAPTCHA patterns
const captchaSelectors = [
    'iframe[src*="recaptcha"]',
    '.g-recaptcha',
    '[data-testid="captcha"]',
    '.captcha',
    '.hcaptcha',
    '.cf-challenge-form',
    '[class*="captcha"]'
];

function checkForInteraction() {
    const hasCaptcha = captchaSelectors.some(selector =>
        document.querySelector(selector) !== null
    );

    if (hasCaptcha) {
        window.autobot_interaction_required = {
            type: 'captcha',
            message: 'CAPTCHA detected - user interaction required',
            timestamp: Date.now()
        };
    }

    // Check for other common interaction patterns
    const commonInteractionTexts = [
        'verify you are human',
        'click to continue',
        'press and hold',
        'solve the puzzle',
        'complete the challenge'
    ];

    const bodyText = document.body.innerText.toLowerCase();
    for (const text of commonInteractionTexts) {
        if (bodyText.includes(text)) {
            window.autobot_interaction_required = {
                type: 'verification',
                message: `Interaction required: ${text}`,
                timestamp: Date.now()
            };
            break;
        }
    }
}

// Check immediately and on DOM changes
checkForInteraction();
new MutationObserver(checkForInteraction).observe(document.body, {
    childList: true,
    subtree: true
});
"""

_ARRAY = re.compile(r"const captchaSelectors = \[.*?\];", re.DOTALL)


def _normalised(script: str) -> str:
    return _ARRAY.sub("const captchaSelectors = [SELECTORS];", script)


def test_detection_script_equals_the_old_one_once_the_selector_array_is_normalised():
    assert _normalised(JS_INTERACTION_DETECTION) == _normalised(_OLD_DETECTION)


def test_selector_list_equals_the_old_array_literal():
    old_array = _ARRAY.search(_OLD_DETECTION).group(0)
    old_items = re.findall(r"^\s*'(.*)',?$", old_array, re.MULTILINE)
    assert tuple(old_items) == CAPTCHA_SELECTORS


def test_is_captcha_interaction_only_for_captcha_type():
    assert is_captcha_interaction({"type": "captcha"}) is True
    assert is_captcha_interaction({"type": "verification"}) is False
    assert is_captcha_interaction(None) is False
