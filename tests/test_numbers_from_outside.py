"""No number that is not finite gets in from outside.

NaN compares false with everything, so a NaN limit limits nothing and a NaN
target is "inside" every range it is checked against. An infinity passes
every "at least" check. The driver sends neither to a controller
(fws/protocol/wire_values.py), but a route that makes two calls has made the
first by the time the second is refused, and a setting is never sent at all:
it is compared with.

So a number is refused where it comes in. This file asks every way in that
the gateway declares:

- every number in every JSON body of every route, as the OpenAPI document
  describes it;
- every query, path and header parameter that is a number;
- every number in the settings.

It reads the routes from the OpenAPI document, not from a list, so a route
added later is asked too. A place where the document allows anything at all
(no type) cannot be asked this way; each one is named in FREE_FORM with the
test that holds it, and a new one fails here until it is named.
"""
from __future__ import annotations

import ast
import json
import math
import pathlib
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from fws import app as app_mod
from fws import config as config_mod

#: A whole number of 401 digits: no double holds it, and a client can write
#: it. Python reads it as an integer, on which float() raises.
BIG = "1" + "0" * 400
#: As a client can write them. Python reads 1e999 as an infinity. The three
#: in quotes are text: where a number is asked for, a model reads the text
#: of one as that number.
TOKENS = ("NaN", "Infinity", "-Infinity", "1e999", "-1e999",
          '"nan"', '"Infinity"', '"-inf"', BIG)
#: As text, where a number comes in a URL or a header.
TEXTS = ("nan", "inf", "-inf", "Infinity", "1e999", BIG)
VALUES = {"nan": math.nan, "inf": math.inf, "-inf": -math.inf,
          "a whole number of 401 digits": int(BIG)}

_MARK = "__not_finite_goes_here__"
REPO = pathlib.Path(__file__).resolve().parent.parent

Path = tuple[Any, ...]


def _leaves(schema: dict, root: dict, seen: tuple[str, ...] = ()
            ) -> Iterator[tuple[Path, str]]:
    """Every place in a document of this schema where a number may stand:
    (the way to it, "number"), or (the way, "free") where anything may.
    The way is made of keys, and 0 for an element of a list."""
    while "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[1]
        if name in seen:
            return                       # a model inside itself: asked once
        seen = (*seen, name)
        schema = root[name]
    several = [s for key in ("anyOf", "oneOf", "allOf")
               for s in schema.get(key, ())]
    for s in several:
        yield from _leaves(s, root, seen)
    kind = schema.get("type")
    if kind == "number":
        yield (), "number"
    elif kind == "array":
        fixed = schema.get("prefixItems")
        if fixed:
            for i, s in enumerate(fixed):
                for way, what in _leaves(s, root, seen):
                    yield (("at", i, len(fixed)), *way), what
        elif schema.get("items"):
            for way, what in _leaves(schema["items"], root, seen):
                yield (0, *way), what
        else:
            yield (0,), "free"
    elif kind == "object" or "properties" in schema:
        for name, s in schema.get("properties", {}).items():
            for way, what in _leaves(s, root, seen):
                yield (name, *way), what
        extra = schema.get("additionalProperties")
        if isinstance(extra, dict) and extra:
            for way, what in _leaves(extra, root, seen):
                yield ("k", *way), what
        elif extra is True or extra == {}:
            yield ("k",), "free"
    elif kind is None and not several and not (
            {"enum", "const", "properties"} & schema.keys()):
        yield (), "free"


def _document(way: Path, leaf: Any) -> Any:
    """The smallest document that has `leaf` at the end of `way`."""
    out = leaf
    for step in reversed(way):
        if isinstance(step, tuple):          # a list of fixed length
            _, index, length = step
            row = [0.0] * length
            row[index] = out
            out = row
        elif step == 0:
            out = [out]
        else:
            out = {step: out}
    return out


def _loc(way: Path) -> tuple[Any, ...]:
    return tuple(step[1] if isinstance(step, tuple) else step for step in way)


def _names(way: Path) -> str:
    return ".".join(str(s) for s in _loc(way)) or "(the body itself)"


def _refused_at(errors: list[dict], loc: tuple[Any, ...]) -> bool:
    """An error at that place, or inside it (a union says which reading of
    it failed by one more step)."""
    return any(tuple(e.get("loc", ()))[:len(loc)] == loc for e in errors)


# ---------------------------------------------------------------- routes
@pytest.fixture
def gateway(fake):
    """The gateway on the simulator. No request here should get past
    validation; one that does must meet the simulator and nothing else."""
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    }))
    with TestClient(app_mod.app) as client:
        yield client, app_mod.app.openapi()


def _operations(doc: dict) -> Iterator[tuple[str, str, dict]]:
    for path, item in doc["paths"].items():
        for method, op in item.items():
            if method in ("get", "put", "post", "delete", "patch"):
                yield method, path, op


def _url(path: str, op: dict) -> str:
    """The path with something in each of its places."""
    for p in op.get("parameters", ()):
        if p["in"] == "path":
            kind = p.get("schema", {}).get("type")
            path = path.replace("{" + p["name"] + "}",
                                "1" if kind in ("integer", "number") else "x")
    return path


#: Places where the OpenAPI document allows anything, so a number in them
#: cannot be refused by its type. Each is checked where it is used; the
#: test that holds that is named beside it. A new one fails
#: test_every_place_that_takes_anything_is_named until it is listed.
FREE_FORM: dict[str, str] = {
    "POST /api/v1/commands/{name}  args.0":
        "tests/test_commands_api.py::TestANumberThatIsNotFinite"
        "::test_in_an_argument",
    "POST /api/v1/invoke/{name}  args.0":
        "tests/test_invoke_api.py::TestNumbersThatCannotBeSent"
        "::test_in_an_argument_of_its_own",
    "POST /api/v1/prompt/drafts  answer.k":
        "tests/test_prompt.py"
        "::TestAHandWrittenAnswerWithANumberThatIsNotFinite::test_in_a_plan",
    "POST /api/v1/templates/plan/build  steps.0.k":
        "tests/test_templates.py::TestANumberThatIsNotFinite"
        "::test_in_a_step_of_a_plan",
    "POST /api/v1/templates/{template_id}/build  params.k":
        "tests/test_templates.py::TestANumberThatIsNotFinite"
        "::test_in_a_field_of_a_template",
    "POST /api/v1/templates/{template_id}/deploy  params.k":
        "tests/test_templates.py::TestANumberThatIsNotFinite"
        "::test_nothing_is_uploaded_for_it",
    "PUT /api/v1/gripper/config  gripper.k":
        "tests/test_gripper_generic.py::TestANumberThatIsNotFinite"
        "::test_the_route_refuses_it_and_keeps_the_gripper",
    "PUT /api/v1/io/signals  signals.0.k":
        "tests/test_signals.py::TestANumberThatIsNotFinite"
        "::test_the_route_refuses_it_and_keeps_the_map",
    "PUT /api/v1/sequences/{name}  steps.0.k":
        "tests/test_teach_release.py::TestANumberInAStep"
        "::test_one_that_is_not_finite_is_refused_by_the_route",
}


class TestBodies:
    def test_every_number_in_every_body_must_be_finite(self, gateway):
        client, doc = gateway
        root = doc["components"]["schemas"]
        passed, asked = [], 0
        for method, path, op in _operations(doc):
            content = op.get("requestBody", {}).get("content", {})
            schema = content.get("application/json", {}).get("schema")
            if schema is None:
                continue
            for way, what in _leaves(schema, root):
                if what != "number":
                    continue
                asked += 1
                text = json.dumps(_document(way, _MARK))
                for token in TOKENS:
                    r = client.request(
                        method, _url(path, op),
                        content=text.replace(f'"{_MARK}"', token),
                        headers={"content-type": "application/json"})
                    detail = (r.json().get("detail")
                              if r.status_code == 422 else None)
                    if not (isinstance(detail, list) and _refused_at(
                            detail, ("body", *_loc(way)))):
                        passed.append(f"{method.upper()} {path}  "
                                      f"{_names(way)} = {token}  "
                                      f"-> {r.status_code}")
        assert asked > 100, asked            # the walk found the bodies
        assert not passed, (
            f"{len(passed)} of {asked * len(TOKENS)} got past validation:\n"
            + "\n".join(passed))

    def test_every_place_that_takes_anything_is_named(self, gateway):
        _, doc = gateway
        root = doc["components"]["schemas"]
        found = set()
        for method, path, op in _operations(doc):
            content = op.get("requestBody", {}).get("content", {})
            schema = content.get("application/json", {}).get("schema")
            if schema is None:
                continue
            for way, what in _leaves(schema, root):
                if what == "free":
                    found.add(f"{method.upper()} {path}  {_names(way)}")
        assert found == set(FREE_FORM), (
            "not named: " + ", ".join(sorted(found - set(FREE_FORM)))
            + " | named but gone: "
            + ", ".join(sorted(set(FREE_FORM) - found)))

    @pytest.mark.parametrize("place", sorted(FREE_FORM))
    def test_the_test_named_for_it_is_there(self, place):
        file, cls, name = FREE_FORM[place].split("::")
        tree = ast.parse((REPO / file).read_text(encoding="utf-8"))
        tests = {(c.name, f.name) for c in tree.body
                 if isinstance(c, ast.ClassDef) for f in c.body
                 if isinstance(f, ast.FunctionDef)}
        assert (cls, name) in tests, FREE_FORM[place]


class TestParameters:
    def test_every_number_in_a_url_or_a_header_must_be_finite(self, gateway):
        client, doc = gateway
        root = doc["components"]["schemas"]
        passed, asked = [], 0
        for method, path, op in _operations(doc):
            for p in op.get("parameters", ()):
                kinds = {what for _, what in _leaves(p.get("schema", {}),
                                                     root)}
                if "number" not in kinds:
                    continue
                asked += 1
                for text in TEXTS:
                    url, params, headers = _url(path, op), {}, {}
                    if p["in"] == "path":
                        url = path.replace("{" + p["name"] + "}", text)
                        url = _url(url, op)
                    elif p["in"] == "query":
                        params[p["name"]] = text
                    elif p["in"] == "header":
                        headers[p["name"]] = text
                    else:
                        continue
                    r = client.request(method, url, params=params,
                                       headers=headers)
                    detail = (r.json().get("detail")
                              if r.status_code == 422 else None)
                    if not (isinstance(detail, list) and _refused_at(
                            detail, (p["in"], p["name"]))):
                        passed.append(f"{method.upper()} {path}  "
                                      f"{p['in']} {p['name']} = {text}  "
                                      f"-> {r.status_code}")
        assert asked, "the walk found no number among the parameters"
        assert not passed, (f"{len(passed)} got past validation:\n"
                            + "\n".join(passed))


# -------------------------------------------------------------- settings
class TestSettings:
    def test_every_number_in_the_settings_must_be_finite(self):
        schema = config_mod.Settings.model_json_schema()
        root = schema.get("$defs", {})
        passed, asked = [], 0
        for way, what in _leaves(schema, root):
            if what != "number":
                continue
            asked += 1
            for name, value in VALUES.items():
                try:
                    config_mod.Settings.model_validate(_document(way, value))
                except ValidationError as e:
                    if _refused_at(e.errors(), _loc(way)):
                        continue
                passed.append(f"{_names(way)} = {name}")
        assert asked > 20, asked
        assert not passed, (f"{len(passed)} of {asked * len(VALUES)} "
                            f"settings took it:\n" + "\n".join(passed))
