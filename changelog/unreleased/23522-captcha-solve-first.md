---
type: fix
scope: captcha
issue: 23522
---
The research browser now tries to solve a CAPTCHA itself before it asks the user. A CAPTCHA that the agent solves (and verifies is gone from the page) returns a normal result with no interaction request. Only an unsolved one is registered with `CaptchaHumanLoop`, as a background task so the browse request still returns its interaction-required response straight away, and it then shows in `GET /api/captcha/pending` and the CAPTCHA banner. The skip, timeout or error of that request resets the session's interaction state. `CaptchaSolverPipeline` is the one agent-side solve step (its human stage is off here; escalation is the caller's), so no second pipeline exists. New knobs: `AUTOBOT_CAPTCHA_AGENT_SOLVE_TIMEOUT_SECONDS`, `AUTOBOT_CAPTCHA_VERIFY_ATTEMPTS`, `AUTOBOT_CAPTCHA_VERIFY_DELAY_SECONDS`. The in-page detection script moved to `research_browser_interaction.py`. Also closes #23523: the reCAPTCHA token from the solving service is now passed to `page.evaluate` as an argument (`captcha_page_actions.inject_recaptcha_token`), never built into script source.
