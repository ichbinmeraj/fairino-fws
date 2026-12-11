# Programs from a prompt

Ask for a program in plain words. A local model answers, the gateway checks
the answer, and a person approves the result before it can run.

```bash
curl -X POST http://127.0.0.1:8000/api/v1/prompt \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "Go to the pose called above_table, wait one second, then go home. Slow."}'
```

Off by default. Turn it on in `fws.toml`:

```toml
[prompt]
enabled = true
llm_url = "http://127.0.0.1:11434/v1"   # Ollama, llama.cpp or LM Studio on this machine
llm_model = "your-model"
```

## The model never writes Lua

It answers with one JSON object, and only one of three kinds:

| `kind` | What it holds | What happens |
|---|---|---|
| `template` | a template id and its parameters | the template build checks them and writes the program |
| `plan` | a flat list of steps in the template engine's step format | the same build, without a template |
| `cannot` | a reason | kept as a draft, so you can see what was missing |

Anything else is refused before it reaches the build: prose, a code block, an
unknown key such as `"lua"`. The program text is always written by the
gateway's own writer from a plan that passed the checks, so the same plan
gives the same program, with the move calls in the form this firmware takes.

When a check fails, its message goes back to the model and it may answer
again, at most `max_repairs` times (default 2). After that the draft is kept
as `failed`, with the failed checks, and has no program.

## Dry by default

A draft is built as a dry run unless the request says `"dry_run": false`: the
same path, process outputs not switched, every move capped at 10 percent
speed. That is the program for a first supervised run. Whether a run is dry is
the requester's choice and part of the draft; the model cannot set it, and an
answer that tries is refused. The real program needs every process output it
switches to be in `[safety] safe_outputs`, so that a stop switches it off
(see [Program templates](templates.md)).

## What the model is given

The templates with their form fields, the step types of a plan, and only
the cell data that exists on this gateway: saved poses, the speed limit and floor
height, the outputs a stop switches off, and, when their files exist in the
data directory, tools and frames (`cell.json`), zones (`zones.json`) and named
signals (`io.json`). A section whose file is missing is left out, not sent
empty, so the model cannot take a default for a measured value. It is told to
answer `cannot` when a position it needs is not in that data.

The request leaves this machine only if you allow it. `llm_url` must be this
machine or a private address; anything else is refused at startup unless
`allow_remote_llm = true`. Proxy settings from the environment are ignored for
this call. A bearer token, if the model server wants one, comes from
`llm_api_key_file`, never from the config.

## Drafts

Every request gives a draft, whatever came of it:

| State | Meaning |
|---|---|
| `ready` | checks passed; the draft holds the plan, the program text and its SHA-256 |
| `failed` | a check still failed after the repair rounds; no program |
| `cannot` | the model said the request cannot be met, and why |
| `deployed` | the program text was uploaded under a name |

```
GET  /api/v1/prompt/drafts
GET  /api/v1/prompt/drafts/{id}
```

A draft records the request, the model, every attempt with its failed checks,
and who asked. It is a record, not a program: it is not on the controller and
cannot be run. Drafts are files under `<data_dir>/prompt_drafts/`.

An answer that did not come from this gateway's model goes through the same
build with `POST /api/v1/prompt/drafts` (`{"answer": {...}}`). That works with
`prompt.enabled` off, since no model is asked. Use it for a plan written by
hand, or one a model on another system wrote.

## Deploy uploads, and never runs

```bash
curl -X POST http://127.0.0.1:8000/api/v1/prompt/drafts/<id>/deploy \
  -H 'X-FWS-Control-Token: <token>' -H 'Content-Type: application/json' \
  -d '{"name": "gen_table.lua"}'
```

Before the upload the answer is built again and must give the same bytes. If a
pose was re-taught, a tool changed or a zone was added since the draft was
made, the hashes differ and the deploy is refused: make a new draft. The
upload needs the `program` lease and is refused while a program is running or
paused, as with any upload.

The program index marks the file `origin: "prompt"` with the draft id, and the
deploy registers these exact bytes with the release gate as a generated
program.

## A person releases it before it runs

A program that came from a prompt never runs on advice alone. Whatever
`release_mode` says, `POST /api/v1/execution/run` and select-and-start refuse
it until these bytes went through the release steps in
[teach-and-release.md](teach-and-release.md):

1. `POST /api/v1/release/programs/<name>/check` runs lint and the path check
   on the controller's copy.
2. `POST .../preview` records that a named person watched the preview.
3. `POST .../approve` releases this hash.

When API keys are in use, the key that asked for the draft cannot approve it:
a second person with their own key does. The workflow policy can narrow the
approvers further. A new draft deployed under the same name has a new hash and
is unreleased again. Without API keys the gateway cannot tell people apart, so
the three steps are still required but the second-person rule cannot be held.

## What this does not do

- It does not make a wrong request right. The checks catch a target that is
  out of reach, past a joint limit, under the floor or inside a zone. They do
  not know that you meant the other table.
- It does not replace the first slow run with a person at the emergency stop.
- It is not a safety function. Nothing here is.
