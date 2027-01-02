# Codebase Analytics Module

This directory contains the refactored `codebase_analytics` API module, split from the original monolithic file (`codebase_analytics.py`, 2996 lines) into a modular structure.

## Module Structure

```
codebase_analytics/
├── __init__.py          (48 lines)   - Module exports and interface
├── models.py           (54 lines)   - Pydantic models (CodebaseStats, ProblemItem, etc.)
├── storage.py         (109 lines)   - Redis and ChromaDB utilities
├── analyzers.py       (729 lines)   - Code analysis functions
├── scanner.py         (628 lines)   - Codebase scanning and indexing
└── routes.py         (1552 lines)   - FastAPI router endpoints (14 routes)
```

## Components

### 1. models.py
Pydantic models for API request/response:
- `CodebaseStats` - Statistics about the codebase
- `ProblemItem` - Code problems and issues
- `HardcodeItem` - Hardcoded values
- `DeclarationItem` - Code declarations (functions, classes, variables)

### 2. storage.py
Storage layer utilities:
- `get_redis_connection()` - Redis client for analytics (follows CLAUDE.md policy)
- `get_code_collection()` - ChromaDB collection for code storage
- `InMemoryStorage` - In-memory fallback storage class

### 3. analyzers.py
Code analysis functions:
- `detect_hardcodes_and_debt_with_llm()` - LLM-based semantic analysis (~85 lines)
- `detect_race_conditions()` - Race condition detection in Python code (~260 lines)
- `analyze_python_file()` - Comprehensive Python file analysis (~260 lines)
- `analyze_javascript_vue_file()` - JS/Vue file analysis (~100 lines)

### 4. scanner.py
Codebase scanning and indexing:
- `scan_codebase()` - Scan entire codebase for analysis (~200 lines)
- `do_indexing_with_progress()` - Background indexing with progress tracking (~400 lines)
- Global state management (locks, task tracking)

### 5. routes.py
FastAPI router with 14 endpoints (~1552 lines):
1. `POST /codebase/index` - Start indexing
2. `GET /codebase/index/status/{task_id}` - Get indexing status
3. `GET /codebase/index/current` - Get current indexing job
4. `POST /codebase/index/cancel` - Cancel indexing
5. `GET /codebase/stats` - Get codebase statistics
6. `GET /codebase/hardcodes` - Get hardcoded values
7. `GET /codebase/problems` - Get code problems
8. `GET /codebase/analytics/charts` - Get chart data
9. `GET /codebase/analytics/dependencies` - Get dependencies
10. `GET /codebase/analytics/import-tree` - Get import tree
11. `GET /codebase/analytics/call-graph` - Get call graph
12. `GET /codebase/declarations` - Get code declarations
13. `GET /codebase/duplicates` - Get duplicate code
14. `DELETE /codebase/cache` - Clear cache

## Backward Compatibility

All imports from the original module still work:

```python
# These imports still work exactly as before
from backend.api.codebase_analytics import router
from backend.api.codebase_analytics import get_redis_connection, get_code_collection
from backend.api.codebase_analytics import analyze_python_file, analyze_javascript_vue_file
from backend.api.codebase_analytics import CodebaseStats, ProblemItem, HardcodeItem
```

## Integration

The module is integrated into the main application via:
- `backend/initialization/routers.py` - Router registration
- `backend/api/analytics_debt.py` - Uses storage utilities

## Anti-Pattern Detectors

Cross-file analysis is provided by `code_analysis/src/anti_pattern_detector.py`
via `AntiPatternDetector.analyze_cross_file_only()`. Detectors surface findings
under `GET /codebase/problems`.

| `AntiPatternType` value       | Introduced | Description |
|-------------------------------|------------|-------------|
| `god_class`                   | #221       | Class with >20 methods / high complexity |
| `feature_envy`                | #221       | Methods that use other classes more than their own |
| `circular_dependency`         | #221       | Module-level import cycles |
| `long_method`                 | #221       | Functions exceeding complexity threshold |
| `data_clump`                  | #221       | Parameter groups that recur across many call sites |
| `dead_code`                   | #221       | Unreferenced classes / methods |
| `lsp_signature_incompatible`  | #6661      | Child overrides that break Liskov Substitution |
| `lsp_exception_contract_changed` | #6661  | Child method throws exceptions not declared in parent |
| `duplicate_enum`              | #6684      | Enum pairs with overlapping value sets (Jaccard ≥ 0.85) |
| `duplicate_class_shape`       | #6684      | Class pairs sharing method-name sets without a shared base |
| `unwired_tracker`             | #6871      | Modules with tracker refs but zero production callers |
| `composable_opportunity`      | #6748      | Vue components repeating the same `<script setup>` reactive boilerplate (≥ 5 files with identical API-call signature → suggest a composable) |

### Tuning notes

- `duplicate_enum` threshold bumped 0.7 → 0.85 (#6755) to suppress severity-scale FP pairs.
- `composable_opportunity` threshold: 5 components. Excludes `src/composables/` and `node_modules/`.

## Last finished results

`utils/last_analysis_results.py` keeps the last finished result of each analysis for each code source, in the
analytics Redis, compressed. `AnalysisSection` there lists the analyses. A run that fails or does not finish writes
nothing, and a request that narrows its answer (filters, a sub-path, other patterns) is not kept.

- `GET /api/analytics/codebase/last-results/{section}?source_id=` answers `success`, `no_data` or `too_large`, and
  503 when the store cannot be read. It needs the same access as the analysis itself.
- The dependency, import tree, duplicate and security score `*/cached` reads fall back to it, and add
  `latest_run: running|failed` when a newer run has no result.
- Retention: `AUTOBOT_LAST_ANALYSIS_RESULT_TTL_SECONDS` (90 days). Size limit:
  `AUTOBOT_LAST_ANALYSIS_RESULT_MAX_BYTES` (32 MiB of JSON). Removing a source removes its results.

## Testing

Run module tests:
```bash
python3 -m pytest tests/unit/test_api_endpoint_migrations.py -k codebase
```

Run consolidation and composable detector tests:
```bash
python3 -m pytest autobot-backend/code_analysis/src/anti_pattern_detector_consolidation_test.py -v
```

## Original File

The original monolithic file is backed up at:
- `backend/api/codebase_analytics.py.bak` (2996 lines)
