# Versioning and the API contract

FWS is pre-1.0. This document says what that means for something you build
against it, so "the interface may change" stops being a shrug and becomes a
promise you can plan around.

## What is under contract

The REST surface at `/api/v1`, as described by the OpenAPI spec served at
`/openapi.json`. A canonical copy is committed to this repository as
[`openapi.json`](https://github.com/ichbinmeraj/fairino-fws/blob/master/openapi.json), and CI fails if the running app's **surface**
drifts from it — the set of operations and their required inputs, which is
what a client actually depends on. (The comparison is semantic, not
byte-exact: FastAPI emits cosmetically different JSON on different dependency
sets, so a byte match would fail for reasons that are not contract changes.)
So the surface cannot change without a commit that a reviewer sees — there are
no silent surface changes, even before 1.0.

The WebSocket streams (`/ws/state`, `/ws/events`) are **not** in the OpenAPI
spec — FastAPI does not describe WebSockets — so they are documented separately
in [`WEBSOCKETS.md`](https://github.com/ichbinmeraj/fairino-fws/blob/master/WEBSOCKETS.md) and their shape is pinned by tests.

## The pre-1.0 promise

While the version is `0.x`:

- **Additive changes happen without notice.** A new route, a new optional
  request field, a new field in a response — these cannot break a client that
  was not using them, so they arrive in any release.
- **Breaking changes are never silent.** Removing a route,
  removing an operation, adding a required parameter or body field, changing a
  type — any of these will be:
  1. called out in [`CHANGELOG.md`](https://github.com/ichbinmeraj/fairino-fws/blob/master/CHANGELOG.md) under the release, and
  2. flagged by CI, which runs `tools/check_contract.py --since <last tag>`
     and classifies every change as additive or breaking.

  A breaking change is a decision someone made and wrote down, not something
  you discover when your integration starts returning 422.
- **From 0.1.0 on, a breaking change moves the middle number.** 0.1.0 is the
  first release without the alpha label. A release that differs from it only
  in its last number (0.1.1, 0.1.2) carries fixes and additive changes. A
  breaking change waits for 0.2.0. The [experimental parts](#experimental-parts)
  are the exception. Every release before 0.1.0 was an alpha, and any of
  them could carry a breaking change.

At 1.0 the third rule tightens: breaking changes will require a major version
bump. The mechanism is already in place; only the promise changes.

## What "breaking" means here

Defined from the client's side — a change that can make a request that worked
yesterday fail today:

| Change | Classification |
|---|---|
| Route or operation removed | **breaking** |
| New required query parameter | **breaking** |
| New required request-body field | **breaking** |
| Type of a field changed | **breaking** |
| New route or operation | additive |
| New optional field | additive |
| A required field made optional | additive |

A fix is not in this table, and it can still change what a client sees:
another status code for a failure, another message, another timing. Such
changes are listed under "Changed" and "Fixed" in the changelog. Read those
parts before a cell moves to a new release.

## Experimental parts

Two parts of FWS are experimental in the 0.1 line:

| Part | Routes | Pages |
|---|---|---|
| Sanding | every route under `/api/v1/sanding` | the page at `/ui/sanding`, the console's sander and sanding pressure cards |
| End effectors | every route under `/api/v1/cell/end-effectors` and `/api/v1/gripper` | the console's end effector cards |

Experimental means two things:

- **Less of it has run on real hardware** than of the rest. Each part's page
  says what has: [sanding](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/sanding.md),
  [end effectors](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/end-effectors.md) and
  [the gripper](https://github.com/ichbinmeraj/fairino-fws/blob/master/docs/io.md).
- **A breaking change can come in any release**, one of the 0.1 line
  included. It is still called out in the changelog and still flagged by CI.

## Checking a change yourself

```bash
# Did I change the surface? (regenerates and diffs the committed spec)
python tools/check_contract.py

# I changed it on purpose — record the new contract:
python tools/check_contract.py --write     # then commit openapi.json

# Is my pending change breaking, versus the last release?
python tools/check_contract.py --since v0.1.0
```

## Pinning

On a cell, pin the exact release you tested against, so that an upgrade is
a decision and not a side effect of an install:

```
fairino-fws==0.1.0           # exact
```

A compatible-release pin takes the later releases of the 0.1 line and never
0.2.0:

```
fairino-fws~=0.1.0           # 0.1.x
```

That fits a client library or a CI job that stays out of the experimental
parts. `pip` installs an alpha only when it is asked to, with `--pre` or
with an exact pin.

Once 1.0 ships, a compatible-release pin (`fairino-fws~=1.0`) will be safe
in the same way, because breaking changes will move the major version.
