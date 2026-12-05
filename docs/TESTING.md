# Testing

## Running the suite

```bash
pip install -r requirements.txt   # includes pytest
python -m pytest -q
```

No CI pipeline is configured in this repository (no `.github/workflows` or equivalent) — the suite is run manually by a developer.

## What is covered

| File | Scope |
|---|---|
| `tests/test_classifier.py` | Rule-based profession classification (`classify_rules`): correct keyword match, fallback to "other" label. |
| `tests/test_files.py` | Path-safety sanitization (`safe_component` strips traversal/separator characters) and file routing + hashing (`route_file`, `sha256_file`). |
| `tests/test_company_workflow.py` | Delivery gating logic (`CompanyWorkflow.dispatch`): non-match skip, closed send-gate no-op, test-application allowlist, successful completion, ambiguous-result → `manual_review` with no retry on a second call. |
| `tests/test_e_estekhdam.py` | Intended to cover e-estekhdam's requirement assessment and delivery-key derivation. |

Coverage is narrow and concentrated on the gating/idempotency logic that determines whether an external write happens — not on the Playwright-driven scraping/automation code, the webhook sender/receiver, the Divar chat adapter, or the panel. None of the browser-automation paths have automated tests; they were validated manually against live sessions per [VALIDATION.md](../VALIDATION.md).

## Known gaps — verified against current source

**`tests/test_e_estekhdam.py` does not match the current `app/e_estekhdam.py` API.** It imports `MANUAL_REVIEW`, `MATCH`, `assess`, and `delivery_key` from `app.e_estekhdam`; none of these names exist in the module as committed (it defines `MATCH_FOR_HR_REVIEW`, `application_key`, `_analyze`, `AdapterSettings`, etc. instead). This import will fail, so this test file cannot currently be collected or run. Either the module was refactored after this test was written, or the test was written against a planned API that was never implemented — the discrepancy should be resolved (update the test to the current module, or restore the names it expects) before relying on this file.

**One assertion in `tests/test_company_workflow.py` checks for text that does not exist in the current implementation.** `test_comment_contains_full_raw_sources_only_in_memory` asserts the literal string `"GetApplicationDetails2 خام (کامل)"` appears in `complete_comment()`'s output. The current `complete_comment()` (in `app/company_workflow.py`) builds a structured field-by-field summary (name, phone, education, work history, etc.) and does not include this string anywhere. This assertion will fail against current code.

Treat `python -m pytest -q` as **not currently green** until these two items are reconciled; do not assume a passing suite without re-verifying after any change to `app/e_estekhdam.py` or `app/company_workflow.py`.

## Manual validation performed historically

[VALIDATION.md](../VALIDATION.md) (dated 2026-09-23) records a packaging-host check that covered only: Python AST parsing of `app/`/`tests/` files, JSON parsing of `config/jobvision.example.json`, the two classifier unit checks, the path-safety unit check, and a manual review of `docker-compose.yml`'s network bindings. It explicitly states Docker was unavailable on that host, so no container build, health check, authenticated end-to-end download, DOM selector calibration, or webhook delivery was verified there. Those remain to be verified against a real target host before relying on this system in production.
