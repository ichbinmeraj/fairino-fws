"""Program templates per job type. See engine.py for what a template is.

    from fws.templates import Context, build, build_plan, list_templates

    ctx = Context(driver=driver, settings=settings, poses=pose_store)
    result = build("paint_rows", {...form values...}, ctx)
    result = build_plan([...steps...], ctx, tool=1)

Both return the same shape: `plan`, `lua` (None when a check failed),
`sha256`, and `checks` as {name, ok, severity, step, text} in plain words.
"""
from __future__ import annotations

from typing import Any

from . import paint, pick_place
from .engine import (
    Context,
    Expansion,
    Field,
    Template,
    TemplateError,
    build_plan,
    build_template,
    check,
)

TEMPLATES: dict[str, Template] = {
    t.id: t for t in (paint.TEMPLATE, pick_place.TEMPLATE)
}


def list_templates() -> list[dict[str, Any]]:
    """Every template with its form fields, for a form or a model to fill."""
    return [t.describe() for t in TEMPLATES.values()]


def get_template(template_id: str) -> Template:
    try:
        return TEMPLATES[template_id]
    except KeyError:
        raise TemplateError(
            f"no template {template_id!r}; there are: "
            f"{', '.join(TEMPLATES)}") from None


def build(template_id: str, params: dict[str, Any], ctx: Context, *,
          dry_run: bool = False) -> dict[str, Any]:
    """Fill one template and check the result. Sends no motion."""
    return build_template(get_template(template_id), params, ctx,
                          dry_run=dry_run)


__all__ = ["TEMPLATES", "Context", "Expansion", "Field", "Template",
           "TemplateError", "build", "build_plan", "check", "get_template",
           "list_templates"]
