"""The web interface: one page and its files, read once when the service starts.

The files stay in memory, so no request reaches the disk, and the page and its files always come
from the same build.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import APIRouter, Request, Response

from rag_system.api.errors import ApiError
from rag_system.api.middleware import ServiceRoute
from rag_system.observability.telemetry import get_logger

# A fixed table: the one of the system can differ, and browsers reject a script of another type.
_CONTENT_TYPES: Mapping[str, str] = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}
_PAGE_TYPE = "text/html; charset=utf-8"

_LOGGER = get_logger(__name__)

router = APIRouter(route_class=ServiceRoute, include_in_schema=False)


@dataclass(frozen=True)
class WebSite:
    """The loaded build. Without a page, the service works without the interface."""

    page: bytes | None = None
    assets: Mapping[str, bytes] = field(default_factory=dict)


def load_site(directory: Path) -> WebSite:
    """Read the build. It never fails: it skips links and every file that it cannot read."""
    page = _read(directory / "index.html")
    if page is None:
        _LOGGER.warning("api.web_missing")
        return WebSite()
    assets = {}
    for path in _list(directory / "assets"):
        if path.suffix in _CONTENT_TYPES and (content := _read(path)) is not None:
            assets[path.name] = content
    return WebSite(page, assets)


def _list(directory: Path) -> list[Path]:
    try:
        return [] if directory.is_symlink() else list(directory.iterdir())
    except OSError:
        return []


def _read(path: Path) -> bytes | None:
    try:
        return None if path.is_symlink() or not path.is_file() else path.read_bytes()
    except OSError:
        return None


@router.get("/")
async def read_page(request: Request) -> Response:
    site: WebSite = request.app.state.site
    if site.page is None:
        raise ApiError("not_found")
    return Response(site.page, headers={"Content-Type": _PAGE_TYPE})


@router.get("/assets/{name}")
async def read_asset(name: str, request: Request) -> Response:
    site: WebSite = request.app.state.site
    content = site.assets.get(name)
    if content is None:
        raise ApiError("not_found")
    return Response(content, headers={"Content-Type": _CONTENT_TYPES[Path(name).suffix]})
