"""The `rag api-key` commands."""

import re
from typing import Annotated, NoReturn

import typer

from rag_system.config import SettingsError, load_settings
from rag_system.domain.errors import ApiKeyStoreError
from rag_system.domain.models import Role
from rag_system.observability.telemetry import configure_logging
from rag_system.security.api_keys import CLIENT_PATTERN, ApiKeyStore

EXIT_FAILED = 1
EXIT_INVALID = 2

app = typer.Typer(no_args_is_help=True, help="Create, list, and revoke the keys of the API.")


@app.command()
def create(
    client: Annotated[
        str, typer.Option("--client", help="Name of the client: a-z, 0-9, and '-'; at most 40.")
    ],
    role: Annotated[Role, typer.Option("--role", help="Role of every request with this key.")],
) -> None:
    """Create a key and print it. It is shown only once."""
    if not re.fullmatch(CLIENT_PATTERN, client):
        _fail(
            "invalid --client; expected 1 to 40 characters of a-z, 0-9, and '-', "
            "without '-' at the start",
            EXIT_INVALID,
        )
    store = _open_store()
    try:
        key = store.create(client, role)
    except ApiKeyStoreError as error:
        _fail(f"API keys: {error}")
    typer.echo(key)
    typer.echo("Save this key now: it cannot be shown again.", err=True)


@app.command(name="list")
def list_keys() -> None:
    """Show the ID, client, role, creation time, and state of each key."""
    try:
        keys = _open_store().load()
    except ApiKeyStoreError as error:
        _fail(f"API keys: {error}")
    if not keys:
        typer.echo("no API keys")
    for key in keys:
        typer.echo(
            f"{key.key_id} client={key.client} role={key.role.value} "
            f"created={key.created_at.isoformat(timespec='seconds')} "
            f"state={'active' if key.active else 'revoked'}"
        )


@app.command()
def revoke(key_id: Annotated[str, typer.Argument(help="ID shown by `rag api-key list`.")]) -> None:
    """Revoke a key for good."""
    try:
        found = _open_store().revoke(key_id)
    except ApiKeyStoreError as error:
        _fail(f"API keys: {error}")
    if not found:
        # The argument is not repeated, because it could be a full key given by mistake.
        _fail("unknown key ID; see `rag api-key list`")
    typer.echo(f"revoked {key_id}")


def _open_store() -> ApiKeyStore:
    try:
        settings = load_settings()
    except SettingsError as error:
        _fail(f"Configuration:\n{error}", EXIT_INVALID)
    configure_logging(settings.log_level)
    return ApiKeyStore(settings.api.keys_path)


def _fail(cause: str, code: int = EXIT_FAILED) -> NoReturn:
    typer.echo(f"FAIL {cause}", err=True)
    raise typer.Exit(code) from None
