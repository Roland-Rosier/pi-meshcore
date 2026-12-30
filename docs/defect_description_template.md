# Defect Description Template

Purpose: A single, machine-and-human-readable template that every defect recorded in `.plans/KNOWN_DEFECTS.md` must conform to. Fields marked **[REQUIRED]** are mandatory; fields marked **[OPTIONAL]** may be omitted when not applicable.

---

## 1. Quick-Reference Table Template

Copy this table for each defect and fill in every cell. Use `—` (em dash) for fields that do not apply.

| Field | Value |
|-------|-------|
| **Defect ID** | `<section>.<subsection>.<item>` — e.g. `§1.3`, `§4.3`, `CR-1`, `H-7`, `M-14` |
| **Title** | Short descriptive name (max ~80 chars) |
| **Severity** | `CRITICAL` \| `HIGH` \| `MEDIUM` \| `LOW` |
| **Classification** | `BUG` \| `REGRESSION` \| `NEW` \| `PRE-EXISTING` \| `KNOWN LIMITATION` \| `DESIGN DECISION` \| `INVALID` \| `OUTDATED` |
| **Status** | `Pending` \| `Open` \| `Fixed` \| `Partially Fixed` \| `Design Decision` \| `Do Not Fix` \| `Invalid` \| `Outdated` \| `Deferred` \| `Tracked` \| `Closed` \| `Won't Fix` |
| **Type** | `protocol` \| `api` \| `documentation` \| `security` \| `performance` \| `type-annotation` \| `error-handling` \| `concurrency` \| `resource-leak` \| `style` \| `test-infra` \| `build-config` \| other |
| **File** | Absolute-or-repo-relative path, e.g. `src/pi_lora/framework/module_manager.py` |
| **Lines** | Line range when detected, e.g. `232-270` or `57-64` |
| **Surrounding Context** | 1–2 lines of adjacent code or function name so the defect can be re-located if lines shift |
| **Finding** | One-paragraph description of what is wrong |
| **Action** | What must be done to remediate (or what was done) |
| **Resolution** | How it was resolved, or why it was not fixed; include plan number if applicable |
| **Anti-Regression Comment** | Inline comment added to source (verbatim or `—` if none) |
| **Origin** | Source review, e.g. `code_review-14.1.json`, `plan-28.md`, `code_review-28.6` |
| **Plan Fixed In** | Plan number, e.g. `Plan-28`, `Plan-15`, `—` if not yet fixed |
| **Validation** | How verified, e.g. `pytest 955 passed`, `mypy --strict 0 issues`, `ruff 0 violations`, `semgrep 0 findings` |
| **Cross-References** | Links to related docs/plans/code, e.g. `docs/patterns/exception_handling.md`, `plan-28.md` |
| **Notes** | Additional background, trade-offs, or migration path |

---

## 2. Expanded Bullet-Point Template

Use this expanded form when the table above does not provide enough space. Every field below maps 1:1 to the table fields above.

```markdown
### <Defect ID> — <Title> <Status Badge>

- **Defect ID**: `<section>.<subsection>.<item>` — e.g. `§1.3`, `CR-1`, `H-7`
- **Title**: Short descriptive name
- **Severity**: `CRITICAL` \| `HIGH` \| `MEDIUM` \| `LOW`
- **Classification**: `BUG` \| `REGRESSION` \| `NEW` \| `PRE-EXISTING` \| `KNOWN LIMITATION` \| `DESIGN DECISION` \| `INVALID` \| `OUTDATED`
- **Status**: `Pending` \| `Open` \| `Fixed` \| `Partially Fixed` \| `Design Decision` \| `Do Not Fix` \| `Invalid` \| `Outdated` \| `Deferred` \| `Tracked` \| `Closed` \| `Won't Fix`
- **Type**: `protocol` \| `api` \| `documentation` \| `security` \| `performance` \| `type-annotation` \| `error-handling` \| `concurrency` \| `resource-leak` \| `style` \| `test-infra` \| `build-config` \| other
- **File**: `src/pi_lora/<subsystem>/<module>.py`
- **Lines**: `<start>-<end>` (line range when first detected)
- **Surrounding Context**: `<function name> / <1–2 lines of adjacent code>` — enables re-location if line numbers shift
- **Finding**: `<One paragraph describing what is wrong, why it matters, and the observable symptom>`
- **Action**: `<What must be done to remediate; or what was already done>`
- **Resolution**: `<How it was resolved, or why it was deliberately not fixed; include plan number if applicable>`
- **Anti-Regression Comment**: `<Verbatim inline comment added to source code, or "—" if none>`
- **Origin**: `<Source review, e.g. code_review-14.1.json / plan-28.md / code_review-28.6>`
- **Plan Fixed In**: `<Plan number, e.g. Plan-28, or "—" if not yet fixed>`
- **Validation**: `<How verified, e.g. pytest N passed / mypy --strict 0 issues / ruff 0 violations / semgrep 0 findings>`
- **Cross-References**: `<Links to related docs/plans/code, e.g. docs/patterns/exception_handling.md, plan-28.md>`
- **Notes**: `<Additional background, trade-offs, or migration path>`
```

---

## 3. Severity Scale (Classification Reference)

| Severity | Definition |
|----------|------------|
| **CRITICAL** | Production blocker; data loss, crash, security exposure, or silent corruption. Must fix before release. |
| **HIGH** | Significant functional defect or reliability risk; degrades production behavior. |
| **MEDIUM** | Moderate impact; maintainability, clarity, or edge-case correctness issue. |
| **LOW** | Cosmetic, style, or minor cleanup with negligible runtime impact. |

| Classification Modifier | Definition |
|-------------------------|------------|
| `BUG` | Incorrect behavior vs. intended specification. |
| `REGRESSION` | Defect introduced by a prior fix/change. |
| `NEW` | First-time discovery, not present in earlier reviews. |
| `PRE-EXISTING` | Defect existed before the current hardening spike. |
| `KNOWN LIMITATION` | Accepted trade-off; documented but not actionable now. |
| `DESIGN DECISION` | Deliberate architectural choice, not a defect to fix. |
| `INVALID` | Reviewer self-corrected; not a real defect. |
| `OUTDATED` | No longer applies to current codebase state. |

| Status | Definition |
|--------|------------|
| `Pending` | Identified, awaiting triage/action. |
| `Open` | Triaged, accepted for work. |
| `Fixed` | Remediated in source; validated. |
| `Partially Fixed` | Some remediation done; residual risk remains. |
| `Design Decision` | Deliberately kept as-is; documented rationale. |
| `Do Not Fix` | Explicitly rejected; rationale documented. |
| `Invalid` | Not a real defect; closed without action. |
| `Outdated` | No longer relevant to current code. |
| `Deferred` | Postponed to a future plan/cycle. |
| `Tracked` | Monitored but no immediate action planned. |
| `Closed` | Resolved and archived. |
| `Won't Fix` | Explicitly declined; no future action planned. |

| Type | Definition |
|------|------------|
| `protocol` | Wire/protocol contract violation (SPI, LoRa, blackboard, command bus). |
| `api` | Public API usability, signature, LSP, or ergonomics issue. |
| `documentation` | Docstring, comment, or README drift/omission. |
| `security` | OOM, injection, auth, or privilege-escalation risk. |
| `performance` | Unnecessary allocation, busy-wait, or scaling bottleneck. |
| `type-annotation` | Missing/wrong type hints, mypy gaps. |
| `error-handling` | Swallowed exceptions, missing chaining, wrong exception types. |
| `concurrency` | Race condition, deadlock, lock misuse, thread-safety. |
| `resource-leak` | FD, memory, or handle leak. |
| `style` | Formatting, naming, unused imports. |
| `test-infra` | Test helper, mock, fixture, or CI configuration issue. |
| `build-config` | pyproject.toml, ruff, mypy, semgrep configuration. |

---

## 4. Worked Example (Filled In)

```markdown
### §1.3 — CancelledError Swallowed in Application Lifecycle 🟡 PARTIALLY FIXED

- **Defect ID**: `§1.3`
- **Title**: `CancelledError` Swallowed in Application Lifecycle
- **Severity**: `HIGH`
- **Classification**: `REGRESSION`
- **Status**: `Partially Fixed`
- **Type**: `error-handling`
- **File**: `src/pi_lora/framework/application.py`
- **Lines**: `86-88, 135-207`
- **Surrounding Context**: `start()`, `stop()`, and `_cleanup_partial_start()` — methods that catch `(Exception, asyncio.CancelledError)` and treat cancellation as a regular error
- **Finding**: `start()`, `stop()`, and `_cleanup_partial_start()` catch `(Exception, asyncio.CancelledError)` and treat cancellation as a regular error. `CancelledError` must be caught separately, state cleared, then re-raised to preserve cancellation semantics.
- **Action**: Split `except (Exception, asyncio.CancelledError):` into separate `except Exception:` and `except asyncio.CancelledError:` handlers in all three methods. Re-raise `CancelledError` after cleanup.
- **Resolution**: Partially fixed in Plan-17/18 via `_cleanup_and_reraise_cancellation()` which handles 4 exception cases correctly. Regressions introduced in Plan-17/18 remain CRITICAL/HIGH blockers.
- **Anti-Regression Comment**: `PLAN-14 FIX (code_review-12.1 finding 4 / KNOWN_DEFECTs §1.3): enforce canonical 4-case handler order CancelledError→ExceptionGroup→Exception→BaseException...`
- **Origin**: `code_review-11.1.json`
- **Plan Fixed In**: `Plan-17/18 (partial); Plan-14 (handler ordering)`
- **Validation**: `pytest 955 passed (incl. all 6 TestCancellationSemantics tests)`, `mypy --strict 0 issues`, `ruff all passed`, `semgrep 0 findings`
- **Cross-References**: `docs/exception_handling.md` (PEP 3134), `docs/patterns/exception_handling.md`, `application.py:331-375`
- **Notes**: `except BaseException` catches `KeyboardInterrupt`/`SystemExit`/`GeneratorExit`; on Python 3.13+ `asyncio.CancelledError` is a `BaseException`, so handler ordering is fragile across versions.
```

---

## 5. Anti-Regression Comment Convention

When a defect is fixed, add an inline comment at the source location using this canonical format:

```python
# PLAN-<N> FIX (<origin reference> / KNOWN_DEFECTs <Defect ID>): <one-line summary of what was fixed and why>.
```

Example:
```python
# PLAN-28 FIX (§46.1.23): iterate StateBits enum directly; set() wrapper unnecessary (enum yields unique members).
# Perf-only elimination; state_instances cache identical.
```

This comment is cross-referenced in the defect's **Anti-Regression Comment** field so future maintainers can trace the fix back to the defect record.

---

## 6. How to Migrate Legacy Defects into This Template

Every legacy defect block in `.plans/KNOWN_DEFECTS_orig.md` maps to the template as follows:

| Legacy Element | Template Field |
|----------------|----------------|
| `### §46.1.23 — ... ✅ FIXed (Plan-28)` | Defect ID + Title + Status |
| `**File**: \`path:line\`` | File + Lines |
| `**Finding**: ...` | Finding |
| `**Type**: **SEVERITY** — Category` | Severity + Type |
| `**Action**: ...` | Action |
| `**Resolution**: ✅ ...` | Resolution + Plan Fixed In |
| `**Anti-regression comment**: ...` | Anti-Regression Comment |
| `Cross-reference: ...` | Cross-References |
| `Sources: code_review-N.json / plan-N.md` | Origin |
| `**Severity**: ...` | Severity (duplicated in some blocks) |
| `**Status**: ✅ RESOLVED in Plan-N` | Status + Plan Fixed In |

If a legacy block lacks a field, enter `—` (not known / not applicable) rather than leaving the field blank.
