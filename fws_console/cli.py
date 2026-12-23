"""`fws-console` -- the gateway, plus an operator UI mounted on it.

This module deliberately owns none of the gateway's behaviour. It calls
`fws.cli.main()` with a `configure_app` hook, so every flag, every
configuration path and every startup safety check is the gateway's own. All
this module adds is a static mount.

Serving the UI from the gateway's own origin is not a convenience. FWS ships
no CORS middleware, on purpose, so a page served from anywhere else could not
call the API at all. Same origin, same process, no exception to make.
"""
from __future__ import annotations

import pathlib
import sys
from importlib.metadata import PackageNotFoundError, distribution

WEB = pathlib.Path(__file__).parent / "web"
MOUNT = "/console"

#: The package the console was until it moved into fairino-fws, and its
#: releases that install fws_console/ and the `fws-console` command. From
#: 0.1.0a6 that package is empty and only points here.
OLD_PACKAGE = "fairino-fws-console"
OLD_RELEASES = frozenset(f"0.1.0a{n}" for n in range(6))


def old_package_notice(lookup=None) -> str | None:
    """What to tell someone who still has the old console package installed.

    Two packages that install the same files do not know of each other: the
    page on disk is the one installed last, and removing the old package
    afterwards removes this package's page with it. So the order of the two
    commands matters. None when there is nothing to say.
    """
    try:
        version = (lookup or distribution)(OLD_PACKAGE).version
    except PackageNotFoundError:
        return None
    if version not in OLD_RELEASES:
        return None
    return (
        f"fws-console: the old package {OLD_PACKAGE} {version} is still "
        "installed.\n"
        "  The console is part of fairino-fws now. Both packages install the "
        "same files,\n"
        "  so the page served here may be the old one. To put it right:\n"
        f"    pip uninstall {OLD_PACKAGE}\n"
        "    pip install --force-reinstall --no-deps fairino-fws\n"
    )


def configure_app(app, settings) -> None:
    """Mount the console onto an already-built gateway application.

    Mounted at /console rather than /, because the gateway answers GET / with
    a JSON service descriptor and a static mount there would shadow it.
    """
    from fastapi.staticfiles import StaticFiles

    if not WEB.is_dir():  # pragma: no cover - a broken install, not a state
        raise RuntimeError(f"console assets missing at {WEB}")

    app.mount(MOUNT, StaticFiles(directory=WEB, html=True), name="console")

    # The console must load before it can ask for an API key; a page that
    # requests a credential cannot itself require that credential. Only this
    # prefix opens — every /api/v1 call the page makes still needs the key.
    from fws.auth import register_open_path
    register_open_path(MOUNT)

    # no-cache means "revalidate every load", not "never cache": unchanged
    # files still answer 304. Without it browsers serve the ES modules from
    # heuristic cache indefinitely, and a console update leaves an operator
    # running new HTML against old JavaScript — a broken, half-updated UI.
    @app.middleware("http")
    async def _console_revalidate(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(MOUNT):
            response.headers.setdefault("cache-control", "no-cache")
        return response

    # A person who types the gateway's address into a browser means the
    # console. Only a browser asking for a page is sent there; every other
    # client still gets the JSON service descriptor at GET /.
    @app.middleware("http")
    async def _browser_root_to_console(request, call_next):
        if (request.method == "GET" and request.url.path == "/"
                and "text/html" in request.headers.get("accept", "")):
            from starlette.responses import RedirectResponse
            return RedirectResponse(f"{MOUNT}/", status_code=307)
        return await call_next(request)

    port = settings.server.port
    print(f"  console          http://localhost:{port}{MOUNT}/", flush=True)


def main(argv: list[str] | None = None) -> int:
    from fws.cli import main as gateway_main

    notice = old_package_notice()
    if notice:
        print(notice, file=sys.stderr, flush=True)
    return gateway_main(
        argv, configure_app=configure_app, prog="fws-console",
        description="The FWS gateway with its operator console: the same "
                    "options as fws, and the console's page at "
                    f"http://localhost:PORT{MOUNT}/ (a browser that opens / "
                    "is sent there).")


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
