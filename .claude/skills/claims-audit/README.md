# Claims Audit - Report Generator & Issue Filer

This directory contains the report generation and issue filing components of the claims-audit pipeline.

## Components

### Phase 3: `generate_report.py` — Report Generator

Generates human-readable `docs/verification.md` from `docs/verification-inventory.json`.

**Usage:**
```bash
# Generate from default paths
python3 .claude/skills/claims-audit/generate_report.py

# Custom paths
python3 .claude/skills/claims-audit/generate_report.py \
  --inventory path/to/inventory.json \
  --output path/to/verification.md
```

**Output Format:**
- Header with auto-generated notice, last verified date, source issue link
- Summary table with claim counts and percentages by status
- Category sections (Infrastructure, API, Features, Architecture)
- Discovery issue links for broken claims
- Footer with regeneration instructions

**Features:**
- ✅ Categorization by infrastructure/api/features/architecture
- ✅ GitHub permalinks to exact code locations
- ✅ Summary percentages and distribution
- ✅ Multiple evidence types (endpoint, service, test, implementation)
- ✅ Discovery issue links
- ✅ Clean markdown tables

### Phase 4: `file_issues.py` — Issue Filer

Files discovery issues for broken claims found during verification.

**Usage:**
```bash
# File issues for all unfiled broken claims, in the repository whose files change when they are fixed
python3 .claude/skills/claims-audit/file_issues.py --repo mrveiss/AutoBot-AI

# Dry run to see what would be filed
python3 .claude/skills/claims-audit/file_issues.py --repo mrveiss/AutoBot-AI --dry-run

# Use custom inventory path
python3 .claude/skills/claims-audit/file_issues.py --repo mrveiss/AutoBot-AI --inventory-path /path/to/inventory.json
```

**Features:**
- Loads verification inventory from `docs/verification-inventory.json`
- For each claim with `status: "broken"` and no `discovery_issue` field:
  - Checks the same repository for duplicate issues
  - Files a new discovery issue with structured body
  - Updates inventory with the filed issue URL
- Skips claims that already have discovery issues filed
- Provides summary of filed issues
- Exits with 1 when a broken claim still has no issue after a run that was not a dry run

**Issue Format:**
```markdown
## Finding
**Capability:** <capability name>
**Claim source:** [file:line](link)
**Status:** ❌ broken

## Evidence
<evidence found or "No evidence found">

## Details
<notes from verification>

## Impact
<description of user impact>

## Suggested Fix
<concrete steps to resolve>

## Related
- Verification report
- Verification inventory
- Parent issue #7359
```

**Duplicate Detection:**
Before filing, looks through open and closed issues for one with exactly the title this script gives the claim.

## Integration with Claims Audit

Full claims-audit workflow:

1. **Phase 1** (`extract_claims.py`) - Extract claims from docs
2. **Phase 2** (`verify_claims.py`) - Check the inventory's claims, and write what a person has to decide to
   `claims-review.json`. It never changes a status, and an extracted claim that is not in the inventory is only listed
3. **Phase 3** (this dir, `generate_report.py`) - Generate the verification report from the inventory
4. **Phase 4** (this dir, `file_issues.py`) - File discovery issues for broken claims

## Testing

Run unit tests:
```bash
python3 -m pytest .claude/skills/claims-audit -v
```

**Test coverage:**
- Inventory loading and saving
- Duplicate issue checking
- Issue body generation
- Broken claim processing
- Skipping already-filed and wired claims
- The whole pipeline, from a document to a dry-run filing (`test_claims_pipeline.py`)
