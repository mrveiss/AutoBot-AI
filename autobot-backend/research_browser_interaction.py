# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""In-page interaction / CAPTCHA detection scripts for the research browser (#620, #23522).

Moved out of ``research_browser_manager.py`` (a grandfathered large file) so the CAPTCHA
solve-first step can share the one selector list with the detection script.
"""

import json

# Selectors that mark a CAPTCHA widget on the page; the one list used by detection and re-check.
CAPTCHA_SELECTORS = (
    'iframe[src*="recaptcha"]',
    ".g-recaptcha",
    '[data-testid="captcha"]',
    ".captcha",
    ".hcaptcha",
    ".cf-challenge-form",
    '[class*="captcha"]',
)

_SELECTORS_PLACEHOLDER = "__CAPTCHA_SELECTORS__"


def is_captcha_interaction(interaction_data: dict | None) -> bool:
    """True when the page's interaction flag reports a CAPTCHA (not another verification prompt)."""
    return bool(interaction_data) and interaction_data.get("type") == "captcha"


# Re-check used after an agent-side solve: is any CAPTCHA widget still on the page?
JS_CAPTCHA_PRESENT = f"{json.dumps(list(CAPTCHA_SELECTORS))}.some(s => document.querySelector(s) !== null)"

# Clear the flag set by the detection script once the CAPTCHA is solved.
JS_CLEAR_INTERACTION_FLAG = "window.autobot_interaction_required = null"

_JS_DETECTION_TEMPLATE = """
// Detect common CAPTCHA patterns
const captchaSelectors = __CAPTCHA_SELECTORS__;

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

# Issue #620: JavaScript snippet for CAPTCHA and interaction detection
JS_INTERACTION_DETECTION = _JS_DETECTION_TEMPLATE.replace(_SELECTORS_PLACEHOLDER, json.dumps(list(CAPTCHA_SELECTORS)))
