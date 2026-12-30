---
name: Release Checklist
about: Steps for doing a new release (see RELEASING.md for detail)
title: Release vX.Y.Z
labels: ''
assignees: ''

---

Assumes the TalkPipe and TalkPipe Vault releases this depends on are
already out and working. The application itself must be tried against a
real model: the suite is not enough. An agent may do the preparation; a
person does the publication.

**Preparation**

- [ ] Version is valid for its kind and branch; `main` up to date, CI green, working tree clean
- [ ] `talkpipe[libraries]` and `talkpipe-vault` floors in `pyproject.toml` match what this release needs and are on PyPI (a pre-release floor only in a pre-release; `uv lock` if changed, in its own MR)
- [ ] Alembic migration committed for any model change
- [ ] CHANGELOG: `## Unreleased` → `## X.Y.Z (YYYY-MM-DD)`, fresh empty section above, on `chore/release-X.Y.Z`
- [ ] `pytest`, `TALKPIPE_CHECK_SIGNATURES=1 pytest`, `ruff check .`, `ruff format --check .`, `mypy`, `uv lock --check`
- [ ] `bandit` and `safety`, as the `security-scan` job runs them
- [ ] Build the wheel (`SETUPTOOLS_SCM_PRETEND_VERSION=X.Y.Z python -m build`, `twine check`) and install it into a **new** virtual environment; version is `X.Y.Z`; `findReferences`, `formatReferences` and `suggestParagraph` register
- [ ] Application test, web UI (`writing-assistant`, scratch database, a real model, e.g. Ollama)
    - [ ] register, log out, log in; second account cannot see the first one's documents
    - [ ] AI Settings: Test Connection passes, wrong model reported, choice survives reload
    - [ ] Ideas / Rewrite / Improve / Proofread on a multi-section document; queued requests run in order; accept a suggestion
    - [ ] Save, Save As, Open, snapshot + Revert, Export + Import, Delete
    - [ ] Word: import a `.docx`, edit, download with tracked changes
    - [ ] Reference library: index a folder; search and agent lookups use and cite a note
    - [ ] `/docs` renders; `--disable-custom-env-vars` refuses per-user Connection fields
- [ ] Application test, `writing-assistant-tui`: login, open/edit, `F5`–`F8` + `Ctrl+U`, `F3` settings round-trip with web UI, usable at 60×16 and in tmux
- [ ] Application test, `writing-assistant-create-superuser` and `writing-assistant-admin` (list/info/reset-password/toggle-active)
- [ ] Composer, when the segments changed: the reference segments listed under "Search documents" and `suggestParagraph` under "Ask a language model", a `suggestParagraph` script runs, `formatReferences` offered after `vaultSearch`, a `findReferences` script runs, Check reports the folder's state
- [ ] Reference lookup: `python tests/live/check_references.py --release --model gpt-oss:120b-cloud` exits 0; the README's figures updated from the run
- [ ] Documentation examples added or changed in this release run as written
- [ ] Container built with `APP_VERSION`, serves login page, reports the version, data survives restart
- [ ] Upgrade check: database from the previous release migrates on startup; user, document, snapshot intact
- [ ] Report posted here: each step's result, the model used, what could not be run, the MR link

**Publication**

- [ ] Review the report, try by hand what the agent could not see, merge the MR
- [ ] CI green on the merge commit on Gitea
- [ ] `git push github main`; CI green on GitHub
- [ ] Tag the merge commit on `main` (`git tag -a vX.Y.Z -m vX.Y.Z`) and push the tag to both hosts
- [ ] Final release only: advance `stable` to the tag on both hosts
- [ ] Publish the release for the tag on GitHub (pre-release for alphas/betas/rcs); watch `publish-package` and the container build finish
- [ ] Verify: `pip install talkpipe-writing-assistant==X.Y.Z` in a fresh venv, `writing-assistant` serves http://localhost:8001; published container image starts and reports the version
