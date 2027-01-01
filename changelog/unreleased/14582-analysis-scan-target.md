---
type: fix
scope: backend
issue: 14582
---
The code analysis tools scan the directory they are given instead of src/ and backend/, honour --pattern, and fail when no file matches instead of reporting clean code. run_code_analysis.py now allows each script AUTOBOT_CODE_ANALYSIS_SCRIPT_TIMEOUT_SECONDS (default 1800) instead of 60 seconds.
