"""Client for a local model that speaks the OpenAI chat API.

Used only by fws/prompt_api.py. The model is asked for ONE JSON object and
nothing it returns is executed or uploaded: the answer is parsed, checked by
the template build, and shown to a person. This module therefore treats the
model as an untrusted text source and does three things only: send, bound,
parse.

Standard library only, like the wire layer. Proxies from the environment are
ignored on purpose: the request carries the cell's poses and signal names,
and an HTTP(S)_PROXY variable set for some other tool must not route that
off the machine.
"""
from __future__ import annotations

import json
import pathlib
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

MAX_ANSWER_BYTES = 256 * 1024


class LLMError(RuntimeError):
    """The model could not be asked, or did not answer with a JSON object.

    kind: 'unreachable' (no answer), 'refused' (HTTP error from the model
    server), 'not_json' (an answer that is not one JSON object).
    """

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass
class Answer:
    data: dict[str, Any]
    text: str
    model: str
    schema_mode: str          # how the JSON was asked for: json_schema | json_object


def _post(url: str, body: dict, token: str | None, timeout: float) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            raw = r.read(MAX_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as e:
        detail = e.read(2000).decode("utf-8", "replace")
        raise LLMError("refused", f"model server answered {e.code}: "
                                  f"{detail[:300]}") from e
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise LLMError("unreachable",
                       f"model server did not answer: {e}") from e
    if len(raw) > MAX_ANSWER_BYTES:
        raise LLMError("not_json", "the answer is larger than 256 kB")
    try:
        out = json.loads(raw)
    except ValueError as e:
        raise LLMError("not_json",
                       "the model server's reply is not JSON") from e
    if not isinstance(out, dict):
        raise LLMError("not_json", "the model server's reply is not an object")
    return out


_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*\Z", re.S)


def parse_object(text: str) -> dict[str, Any]:
    """The one JSON object in a model's answer.

    Small models wrap JSON in a code fence even when told not to; that is
    unwrapped. Anything else around the object is refused rather than
    searched for a brace: guessing which part of a rambling answer was meant
    is how a wrong plan gets in.
    """
    m = _FENCE.match(text)
    if m:
        text = m.group(1)
    try:
        obj = json.loads(text)
    except ValueError as e:
        raise LLMError("not_json",
                       f"the model's answer is not JSON ({e})") from e
    if not isinstance(obj, dict):
        raise LLMError("not_json", "the model's answer is not a JSON object")
    return obj


def read_token(path: pathlib.Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.read_text().strip() or None
    except OSError as e:
        raise LLMError("unreachable",
                       f"cannot read prompt.llm_api_key_file: {e}") from e


def chat_json(base_url: str, model: str, messages: list[dict[str, str]],
              schema: dict[str, Any], *, token: str | None = None,
              timeout: float = 120.0) -> Answer:
    """Ask for one JSON object that fits `schema`.

    First with response_format json_schema, which Ollama, llama.cpp and LM
    Studio turn into a grammar, so the model cannot emit anything else. A
    server that rejects that form (HTTP 400) is asked once more in plain JSON
    mode; the caller validates the object either way.
    """
    url = base_url.rstrip("/") + "/chat/completions"
    body: dict[str, Any] = {
        "model": model, "messages": messages, "temperature": 0, "seed": 0,
        "stream": False,
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "answer", "schema": schema}},
    }
    mode = "json_schema"
    try:
        out = _post(url, body, token, timeout)
    except LLMError as e:
        if e.kind != "refused" or "answered 400" not in str(e):
            raise
        body["response_format"] = {"type": "json_object"}
        mode = "json_object"
        out = _post(url, body, token, timeout)
    try:
        text = out["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise LLMError("not_json",
                       "the model server's reply has no message") from e
    if not isinstance(text, str) or not text.strip():
        raise LLMError("not_json", "the model returned an empty answer")
    return Answer(data=parse_object(text), text=text,
                  model=str(out.get("model") or model), schema_mode=mode)
