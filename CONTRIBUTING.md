# Contributing

Thanks for your interest in FWS. It talks to a machine that can move, so this
guide is mostly about how to change it safely.

## Opening an issue

Issues start from a form (`.github/ISSUE_TEMPLATE/`). Each asks for the FWS
version, and for a real arm its model and robot software version, because a
report without them can rarely be acted on. "What a controller did" is the
form for an arm or a release that answered differently from what FWS or its
pages say: firmware facts enter `fws/support_matrix.py` only with a source,
and such a report can be one.

A pull request starts from `.github/PULL_REQUEST_TEMPLATE.md`. Its "Safety
note" is the note the section "Safety review" below asks for.

## Before you open a pull request

```bash
pip install -e ".[dev]"
pytest -q -n 4                  # runs entirely against the simulator, no robot
ruff check fws fws_console tools tests      # must be clean
mypy fws/protocol fws/driver.py fws/telemetry.py fws/files.py fws/firmware.py fws/frames.py fws/trust.py fws/access.py fws/finite.py fws/status_loss.py
```

CI runs the tests on Python 3.11, 3.12 and 3.13, and ruff and mypy on 3.12.
3.11 is the documented deployment target (Raspberry Pi OS Bookworm's system
Python) and must stay green.

## Tests

The whole suite runs against an in-process simulator, so you can develop the
gateway with no hardware:

```bash
fws --simulator
```

If a change fixes a bug, add the test that would have caught it. If a change
makes the simulator diverge from the real controller, say so in its docstring —
a test double is only worth having if it is honest about where it is wrong.

## The console

`fws_console/` is the operator console: a static page and the hook that
mounts it on the gateway (`fws-console`). Nothing under `fws/` imports it.

**No build step, no framework, no CDN, no runtime dependencies.** The
browser code is plain ES modules under `fws_console/web/`, served directly
by the gateway. A robot cell is often air-gapped, so every byte the console
needs ships inside the Python wheel. A pull request that adds npm, a bundler
or a `<script src="https://…">` will not be merged. If a feature genuinely
needs a build, that is a deliberate, discussed change to this rule, not a
default.

```bash
fws-console --simulator         # http://localhost:8000/console/
```

Edit a file under `fws_console/web/` and refresh: the gateway serves the
page `no-cache`, so a plain refresh always gets the change.

- `js/main.js` is the shell: telemetry binding, lease, jog, tabs, palette,
  keyboard model.
- `js/panels.js` and `js/devpanels.js` are the operator and developer
  panels. Each is a function that renders into its `<section>` and gets
  `(root, api, log, toast)`.
- `js/view3d.js` and `js/stage-worker.js` draw the arm. The **drag feel is
  frozen**: it was settled over many iterations. Optimise the renderer
  freely, but do not change how a drag behaves.
- `js/ui.js` has dialogs, the command palette and skeletons. Use `dialog()`
  or `confirmGateway()`, never `window.confirm` or `prompt`.
- `css/app.css` is one design system. Sizes come from the `--fs-*` tokens,
  and text colours are measured against both themes: a test derives the
  WCAG ratios again, so a colour that dips below AA fails.

Any value from a gateway answer that goes into `innerHTML` must pass through
`esc()`. Free text belongs in `log()` or `toast()`, which use `textContent`.

The tests under `tests/console/` read the page's files and hold these rules.
The ones under `tests/console/browser/` open the page on the simulator in a
real browser; they need Playwright with Chromium and are skipped without it
(`pip install playwright && playwright install chromium`). CI runs them in a
job of their own, where a browser that cannot start fails the job.
A browser test starts its gateway with the `start_gateway` fixture
(`tests/conftest.py`) and in no other way. That gateway runs
as an installed one does, without the test run's own settings: a write needs
control, and its files stay in the folder it was started in.

## Safety review

A change touching any of these needs a note in the PR describing what you
considered:

- The driver's refusal list and forbidden calls. These are the floor, enforced
  below the API; a rule enforced only at the API boundary is not enough.
- The invoker's gating matrix and typed-route ownership. For some commands the
  typed wrapper *is* the safety property.
- Anything named `stop`. The stop path is never gated, never authenticated, and
  always returns 200.
- `SAFETY.md`. If you change what FWS refuses, change this too, and check the
  claim is true.

## Style

Match the surrounding code. Comments explain *why*, not *what*; a comment that
repeats the code earns nothing. Keep them terse and technical.

Generated registry modules under `fws/protocol/` are machine output — do not
hand-edit them.

## Releasing

Releases publish to PyPI via `.github/workflows/release.yml`, using PyPI
Trusted Publishing (no stored token). To cut a release:

1. Bump `version` in `pyproject.toml`.
2. Update `CHANGELOG.md`.
3. Merge that, and publish the merged commit in one of two ways.

**By a tag.** Tag the commit and push the tag:

```bash
git tag v0.1.0
git push origin v0.1.0
```

The tag starts the workflow, which builds the wheel and the sdist and
publishes `fairino-fws` to PyPI.

**By hand.** Put the notes for the GitHub release on master as
`.github/release-notes/<version>.md`. Then start the workflow: Actions ->
Release -> Run workflow, with the version and the full id of the commit on
master that holds it. It is a dry run unless that box is cleared: the run
holds the two texts against the repository (`tools/check_release.py`: the
commit is on master and holds that version, and neither a tag nor PyPI has
it yet), builds, and ends there. With the box cleared it publishes what it
built, and then makes the tag and the GitHub release at that commit.

What is published to PyPI stays there, so run it dry first.

The one-time PyPI trusted-publisher setup is documented at the top of the
release workflow file.

## Reporting a security issue

See `SECURITY.md`. Please do not open a public issue for anything that could be
used to move a robot.
