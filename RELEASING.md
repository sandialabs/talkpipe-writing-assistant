# Releasing the TalkPipe Writing Assistant

There is no version string to bump. The package version is derived from the
git tag by `setuptools_scm`, so a release is a tag plus a published release
that triggers the publish workflow.

This plan assumes the TalkPipe and TalkPipe Vault releases the assistant
depends on are already out and working: their own release checklists cover
them. What it does **not** assume is that the assistant still works on top
of them: the automated suite exercises the plumbing, but the application
must be tried, against a real model, before the tag goes on. Do not skip
the manual section.

The procedure is the same as TalkPipe's, talkpipe-agents' and the vault's,
with the application test and the upgrade check added. The suite is
released in the order TalkPipe, talkpipe-agents, TalkPipe Vault, then the
assistant.

## Who does what

A release has two halves. **Preparation** is everything that can be checked
before a tag exists, and an agent can do all of it. **Publication** is the
tag, the pushes and the GitHub release, and a person does it. In a regular
release the agent never creates or pushes a tag, never pushes to `stable`,
never pushes to GitHub and never publishes a release. The one exception is
the [security hotfix](#security-hotfix-releases).

A release is driven by a release issue, opened from the *Release Checklist*
template, or by a person asking for it. A person may of course do the
preparation too: the steps are the same.

## Tag conventions

Tags are PEP 440 versions with a `v` prefix. The kind of release decides
where it may be tagged:

| Kind              | Tag         | Example     | Tagged on                      | `stable`         |
|-------------------|-------------|-------------|--------------------------------|------------------|
| Alpha             | `vX.Y.ZaN`  | `v1.2.0a1`  | `main` or a feature branch     | does not move    |
| Beta              | `vX.Y.ZbN`  | `v1.2.0b1`  | `main` only                    | does not move    |
| Release candidate | `vX.Y.ZrcN` | `v1.2.0rc1` | `main` only                    | does not move    |
| Final             | `vX.Y.Z`    | `v1.2.0`    | `main`, then `stable` advanced | moves to the tag |

- Do not use other spellings (`v1.0.0-beta.1`, `v1.0.0.b1`): they only make
  version sorting harder.
- A beta or a release candidate says the work is on `main`. Work that is
  still on a branch can only be an alpha, tagged on that branch.
- A final release and `stable` always agree: `stable`, the repository's
  default branch, is advanced to the tag in the same sitting.
- The assistant follows [semantic versioning](https://semver.org/): PATCH
  for fixes only, MINOR for new features that keep existing databases,
  settings, and the REST API working, MAJOR for changes that break any of
  those.

## Preparation (agent)

The work happens on a topic branch `chore/release-X.Y.Z` off `main`, with a
merge request back into it. A step that fails stops the release: report it
rather than working around it. A fix to the code goes through a merge
request of its own, and the preparation starts again afterwards.

1. **Check the request.** The version is a valid tag of the stated kind and
   higher than the last tag on that line, and the kind is allowed on the
   branch (table above). `main` is up to date, its working tree is clean,
   and its latest CI run is green.
2. **TalkPipe floors.** The `talkpipe[libraries]>=…` and `talkpipe-vault>=…`
   floors in `pyproject.toml` name the lowest releases this version works
   with, and those releases are on PyPI. A release that needs newer ones
   raises the floors and re-locks (`uv lock`) in a merge request of its own
   first. A pre-release floor (`talkpipe[libraries]>=1.5.0b2`) is allowed
   in a pre-release only: a final release of the assistant waits for final
   releases of both.
3. **Database migrations.** If the models changed, an Alembic migration is
   committed, and the upgrade check in the manual section passes against a
   database from the previous release.
4. **Changelog.** Rename the `## Unreleased` section in `CHANGELOG.md` to
   `## X.Y.Z (YYYY-MM-DD)` and add a fresh empty `## Unreleased` above it.
   This is the only change in the merge request, unless a later step turns
   up an error in the documentation.
5. **Tests and the code-quality gate.** `pytest`, then
   `TALKPIPE_CHECK_SIGNATURES=1 pytest`, `ruff check .`,
   `ruff format --check .`, `mypy` and `uv lock --check`. CI installs the
   newest tools its ranges allow, so run the gate with those as well as
   with the locked ones.
6. **Security.** `bandit` and `safety` the way the `security-scan` job runs
   them: the tools in an environment of their own, scanning the packages of
   a second one that holds the assistant.
7. **Build.** The tag does not exist yet, so give the build the version:

   ```bash
   SETUPTOOLS_SCM_PRETEND_VERSION=X.Y.Z python -m build
   twine check dist/*
   ```

   The wheel holds the templates and the static files.
8. **Fresh install.** Install the built wheel in a new environment,
   resolved from PyPI the way a user's install is (not from the lock).
   Check that the installed version is `X.Y.Z` and that importing
   `talkpipe` alone registers `findReferences`, `formatReferences` and
   `suggestParagraph`.
   Steps 9 to 12 run in this environment, against the wheel and not the
   checkout.
9. **Test the application** ([below](#manual-application-test)), with a
   real chat model. An agent carries out everything there that a command, an
   HTTP request or a scripted terminal can show, and says in its report
   what it could only check that way (a page's look, a click) so the person
   knows what is left to try by hand.
10. **The Composer.** For a release that changes the segments or what
    they declare, with `talkpipe[composer]` added to the environment: the
    two reference segments are in the Composer's component list under
    "Search documents" and `suggestParagraph` under "Ask a language
    model", each with a title; a script that uses `suggestParagraph` runs
    against a real model; `formatReferences` is offered after `vaultSearch`; a script
    that uses `findReferences` on an indexed folder runs
    (`chatterlang_script`) and prints the passages; and **Check** on a
    `findReferences` step reports a missing folder, an unindexed one and an
    indexed one correctly.
11. **The reference lookup.** Measure how well `findReferences` finds what
    a library says about a paragraph, with a large tool-calling model
    (the figures in the README are from `gpt-oss:120b-cloud`):

    ```bash
    python tests/live/check_references.py --release --model gpt-oss:120b-cloud
    ```

    It looks 16 paragraphs up in the made-up library in
    `tests/live/library`, has `suggestParagraph` rewrite each, and exits 1
    when a bar is missed:

    | Run | Bar |
    |---|---|
    | No library, 2 rounds | No correction or added detail is right (0 of 8); otherwise the cases are answerable without the library and prove nothing |
    | Plain search, 1 round | The right note, with the fact in its passage, for all 14 paragraphs the library covers |
    | Agent, 5 rounds | The right note with the fact in at least 95% (67 of 70) |
    | | Rewrites correct in at least 95% (38 of 40) |
    | | No fact from the library in the rewrite of a paragraph it does not cover (10 of 10) |
    | | At most 0.5 unrelated passages per lookup |
    | | The agent never fell back to the plain search |

    How often the agent returns nothing for a paragraph the library does
    not cover is reported without a bar. A missed bar stops the release
    like any failed step. Update the figures under "How well the lookup
    works" in the README from this run, in the changelog merge request.
12. **Documentation examples.** Run every example that this release added
    or changed in the README, as written.
13. **Container.** Build the image and run it as the manual section says.
    It must not contain Qt (`pip list` in the image shows no PySide6) once
    the vault floor is a release that asks for `talkpipe[libraries]`.
14. **Report.** Push the merge request and report, on the release issue
    when there is one: the result of each step with its evidence (commands,
    counts), the model used, anything that could not be run and why, the
    merge request link, and the publication commands below with the version
    filled in.

## Publication (person)

1. **Review** the report and the merge request, and merge it. Try by hand
   whatever the report says an agent could not see, in the web interface
   and the terminal interface.
2. **Wait for CI** on the merge commit to pass.
3. **Push to GitHub and resolve any CI/CD issues.** Push `main` and wait
   for CI there; it runs jobs the self-hosted server skips. Nothing copies
   commits between the two hosts. A fix goes through a merge request like
   any other change, and steps 2 and 3 repeat on the new commit, so the tag
   lands on a commit that passes on both hosts.

   ```bash
   git push github main
   ```

4. **Tag** the merge commit on `main` and push the tag to both hosts:

   ```bash
   git checkout main && git pull
   git tag -a vX.Y.Z -m "vX.Y.Z"
   git push origin vX.Y.Z
   git push github vX.Y.Z
   ```

5. **Advance `stable`**, for a final release only. `stable` only ever
   points at a full release, so skip this for alphas, betas and release
   candidates:

   ```bash
   git push origin vX.Y.Z^{commit}:stable
   git push github vX.Y.Z^{commit}:stable
   ```

6. **Publish a release** for the tag on GitHub (*Releases → Draft a new
   release*), marking alphas, betas and release candidates as
   pre-releases. The CI workflow's `release: published` trigger runs
   `publish-package`, which builds the sdist and wheel, `twine check`s
   them, and uploads to PyPI with the `PYPI_API_TOKEN` repository secret;
   the container job (GitHub only) pushes
   `ghcr.io/sandialabs/talkpipe-writing-assistant:<version>` plus `latest`
   (final) or `experimental` (pre-release), for amd64 and arm64. Watch the
   run finish. **Only the GitHub release publishes to PyPI.**
7. **Verify** with a fresh environment:
   `pip install talkpipe-writing-assistant==X.Y.Z`,
   `python -c "from importlib.metadata import version; print(version('talkpipe-writing-assistant'))"`,
   then `writing-assistant` starts and http://localhost:8001/login loads.
   Pull the published container image and check it starts the same way,
   and `curl http://localhost:8001/health` reports the release version
   once started.
8. **Close** the release issue, when there is one.

Nothing is bumped afterwards; the next commit on `main` reports itself as
`X.Y.(Z+1).devN` automatically.

## Manual application test

Run this from a **wheel installed into a new virtual environment** (`python
-m build`, then `pip install dist/*.whl` in a fresh venv), not the editable
checkout — packaging mistakes (missing templates, static files, entry
points, migrations) only show up that way. Use a scratch database
(`--db-path` or `WRITING_ASSISTANT_DB_PATH`) and a real model from any
supported source so suggestions can be judged — Ollama
(`TALKPIPE_OLLAMA_SERVER_URL`) is the keyless choice; OpenAI or Anthropic
work as well. Exercise both interfaces — they share the server but have
separate code paths.

Web (`writing-assistant`, http://localhost:8001):

- Register a new account, log out, log in again; a second account cannot
  see the first one's documents.
- Settings → AI Settings: pick that source and a model it offers, **Test
  Connection** succeeds, a wrong model name is reported; **Save** and
  confirm the choice survives a reload. Set writing style / audience
  metadata.
- Write a document with several sections; each of **Ideas**, **Rewrite**,
  **Improve**, and **Proofread** returns something sensible for the section
  under the cursor; requests made while one is generating are queued and
  run in order; accepting a suggestion replaces the section text.
- Save, Save As, Open; a snapshot exists after saving and **Revert** to it
  restores the earlier text; Export a document and Import it back; Delete.
- Word: **File → Import** a `.docx`, edit a paragraph, and **File →
  Download Word (tracked changes)**; the file opens with the edit as a
  tracked change.
- Reference library: point a document at a folder of notes in **Settings →
  Writing Settings → Reference Library** and index it; with a plain search
  and again with the agent, a suggestion uses a fact that is only in the
  notes and lists the note it came from.
- `/docs` renders the API documentation.
- Start with `--disable-custom-env-vars` and confirm the per-user
  Connection fields are refused.

Terminal (`writing-assistant-tui` against the same server):

- Log in with the account above; the document list matches the web UI;
  open a document, edit, `F5`–`F8` produce suggestions, `Ctrl+U` applies
  one; `F3` AI Settings round-trips a model change that the web UI then
  shows; usable at 60×16 (the documented minimum) and in tmux.

Administration:

- `writing-assistant-create-superuser` creates an admin;
  `writing-assistant-admin list`, `info`, `reset-password`, and
  `toggle-active` behave (see `ADMIN_GUIDE.md`); a deactivated user cannot
  log in.

Container:

- `podman build --build-arg APP_VERSION="$(python3 -m setuptools_scm)" -t
  writing-assistant .` succeeds; `podman run --rm -p 8001:8001 -v
  <data>:/app/data writing-assistant` serves the login page, the version
  it reports matches the tag, and a document survives a container restart.

Upgrade check:

- Install the previous release, register a user and save a document with a
  snapshot, then upgrade to the wheel under test and start it against the
  same database — migrations run on startup, the user logs in, the document
  and snapshot are intact, and generation still works. Anything that cannot
  be migrated must be called out in the changelog.

## Security hotfix releases

Everything above describes a **regular release**: it is cut from `main`
and **a person reviews it**. An agent may prepare one (the changelog, the
merge request, the test runs), but a person reads the result and decides to
tag and publish it. That holds for every release except the one kind
described here.

A **security hotfix** may be carried out by an agent from start to finish,
without review, and only when all of this is true:

- its purpose is to clear the security advisories GitHub reports against
  `stable` (Dependabot alerts);
- every one of them is cleared by raising a dependency's lower bound in
  `pyproject.toml` and re-locking `uv.lock`, with no change under `src/`;
- beyond the floors it contains at most corrections to documentation and
  to code snippets, examples or tutorials that the upgrade made inaccurate.

Anything else is not a hotfix: a change to the source, a new feature, an
advisory with no patched version, a code-scanning or container-scan finding,
a floor that another dependency's cap forbids. That work goes through
`main` as a regular release, with human review. This autonomous procedure
never applies to a regular release.

A hotfix differs from the steps above in these points and no others:

1. **Branch.** It branches off `stable`, not `main`, as
   `chore/security-floors-YYYYMMDD`: the last release plus the floors, and
   nothing from development.
2. **Version.** The next PATCH after the release `stable` points at.
3. **Checks.** Every preparation step still applies, on that branch: the
   changelog, the tests, and the manual application test, which the agent
   carries out itself against the wheel under test. Two
   more: every version the lock moves to must have been on PyPI for at
   least three days, and the package must still install together with the
   released TalkPipe and TalkPipe Vault it depends on (nothing in the suite depends on the
   assistant).
4. **CI.** The branch's final commit must pass on Gitea **and** on GitHub
   before `stable` moves. A merge request into `stable` starts no run; the
   evidence is the push run of the `chore/**` branch.
5. **Merge, tag, publish.** Only then is `stable` advanced, to the same
   commit on both hosts. The tag goes on that commit on `stable` rather than
   on `main`, and the GitHub release is published as in publication step 6.
6. **Afterwards**, as part of the same hotfix, the agent merges `stable`
   back into `main` through a merge request on Gitea, so `main` carries
   the tag and the floors. When CI passes on the merged `main` there, it
   pushes `main` to GitHub and checks CI there as well. It stops for a
   person if the merge conflicts anywhere other than the changelog, the
   lock file or a dependency floor, if GitHub's `main` holds commits that
   Gitea's does not, or if CI fails.

The agent stops and hands the release to a person as soon as one of the
conditions fails, CI fails for a reason that is not an infrastructure fault,
or the testing turns up anything beyond the corrections named above.

## Downstream

Nothing in the suite pins the writing assistant. When a release changes the
REST API the terminal interface uses, the database schema, or the
command-line interface, say so prominently in the changelog and in the
README.
