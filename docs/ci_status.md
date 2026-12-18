# CI Status — pi-lora

**No GitHub CI workflow is configured for this project.**

There is no `.github/workflows/` directory and no CI configuration file present
in the repository. Python version compatibility (requires `>=3.11`, per
`pyproject.toml`) is verified locally, not via GitHub Actions.

## Local Validation

Run the full validation suite with `uv`:

```bash
# 1. Type checking (mypy --strict)
uv run mypy --strict src/

# 2. Linting (ruff)
uv run ruff check src/ tests/

# 3. Test suite (pytest + pytest-asyncio)
uv run pytest tests/

# 4. Security scan (semgrep)
uv run .semgrep/run.sh
```

## Python Versions

`pyproject.toml` declares `requires-python = ">=3.11"` with classifiers for
Python 3.11, 3.12, and 3.13. `mypy` is configured for `python_version = "3.11"`
(the minimum supported version). Local validation should be run on the minimum
supported version at a minimum; testing on 3.12 and 3.13 is recommended where
available.

## Reviewer Guidance

Reviewers should **not** suggest creating `.github/workflows/ci.yml` or any
GitHub Actions workflow. No CI infrastructure is available for this project at
present, and all validation is expected to be performed locally via `uv` as
documented above.
