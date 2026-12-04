# AGENTS.md

Guidance for coding agents that work in this repository.

## Project

knowledge-base is a Python package with the import name `kb`
and a `src/` layout. It supports Python 3.11 and newer.

## Commands

Use the `just` recipes. CI calls the same recipes, so a local pass predicts a
CI pass.

| Recipe | Effect |
| --- | --- |
| `just sync` | Installs the locked environment. |
| `just lint` | Runs ruff, ruff format in check mode, actionlint, and zizmor. Read-only. |
| `just format` | Applies ruff format and the safe ruff fixes. |
| `just type-check` | Runs mypy in strict mode. |
| `just test` | Runs pytest with a 90% branch-coverage floor. |
| `just check` | Runs lint, type-check, and test. Run it before every commit. |
| `just build package-check` | Builds the package, installs the wheel in a clean environment, and smoke-tests it. |
| `just lock` | Updates `uv.lock` after a dependency change. |
| `just release <bump>` | Bumps the version, commits, and tags. Does not push. |

## Rules

- Use uv for every Python operation. Add dependencies with `uv add` or
  `uv add --dev`, and commit `uv.lock`.
- `exclude-newer = "7 days"` in `pyproject.toml` hides releases younger than
  a week. Do not remove it to get a newer release; wait for the release to
  age.
- The version exists only in `pyproject.toml`. Change it with
  `just release`. Code reads it with `importlib.metadata.version()`.
- Workflows call `just` recipes and nothing else, apart from setup steps. To
  change what CI does, change a recipe.
- Actions are pinned to a full commit SHA with a `# vX.Y.Z` comment, every
  checkout sets `persist-credentials: false`, and each workflow starts from
  `permissions: {}`. zizmor enforces this in `just lint`.
- Dependabot does not update these pins, so bump them by hand:
  - `just-version` in every workflow.
  - The uv `version` in the CI lint job. It matches the uv in Dependabot's
    updater, so the lint job proves that Dependabot can update `uv.lock`.
    Raise it, and `required-version` in `pyproject.toml`, only after a
    Dependabot job log shows a newer uv.
- Each test-matrix leg sets `UV_PYTHON`. Without it, uv follows
  `.python-version` and every leg tests the same interpreter.
- A Python version in the test matrix is a support claim. Keep the matrix,
  the classifiers, `requires-python`, ruff's `target-version`, and mypy's
  `python_version` consistent.
- `plan.md` and `notes/` are ignored, except the tracked
  `notes/longterm-plan.md` and `notes/evidence.md`. Record a durable decision
  in a tracked file, or it does not reach other machines.
- The pre-commit hook runs `just lint` and changes nothing. If it fails, run
  `just format`, then commit again.
- A writing command takes its locks through `kb/lock.py`, and it checks the
  agent's text with the secrets check in `kb/secrets.py` before anything is
  written. Only `kb/secrets.py` may import `detect_secrets`.
- Transcript JSON is read only by the host parser modules in `kb/hosts/`; each
  parser produces the neutral session model.
- A Git error does not prove that a commit failed. Determine the outcome from
  `HEAD` before any rollback, and preserve committed or uncertain results.
- An operation cleans up, unstages, or deletes only the paths it created or
  staged.
- Validate persisted data, such as caches, manifests, and sync state, before
  using it.
- A test that a read-only mode writes nothing must check ignored paths too. A
  clean `git status` does not prove it.

## Real data

- Run a checkout as `env -u KB_CONTENT uv run --locked python -m kb`. A bare
  `kb` is the installed tool, and it acts on the configured content repository
  and pushes to its `origin`.
- Test harvest and sync on a scratch clone of the content repository, with
  `XDG_CONFIG_HOME` pointing at a scratch `kb/config.toml`. Before the first
  sync, check that the clone's `origin` is inside the scratch directory. Give
  the clone a Git author identity, or the harvest commit fails.
- Write commit messages to a file and commit with `git commit -F FILE`. In a
  double-quoted `-m` argument, the shell runs a backquoted `kb sync`.

## Evaluation

- `just eval` exits 0 before any ranking change is committed.
- Never add code to make one evaluation case pass. A ranking change is general,
  and its commit reports its effect on every set, including the live set.
- When a case fails because its label is wrong, fix the label and say why in
  the commit. Do not change code to match a wrong label.
- Do not exempt a failing case from the criterion. Report it to the user.
- A lexicon entry must change a stem; the test enforces it.
