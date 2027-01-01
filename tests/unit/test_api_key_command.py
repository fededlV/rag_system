"""Unit tests for `rag api-key` (S2.1, S2.2, S2.4)."""

import hashlib
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from tests.unit.test_api_keys import DAMAGED, KEY_FORMAT, entry, write_keys

RUNNER = CliRunner()
KEYS = Path(".rag/api_keys.json")
COMMANDS = {
    "create": ["create", "--client", "web", "--role", "viewer"],
    "list": ["list"],
    "revoke": ["revoke", "0123abcd"],
}


def create(client: str, role: str) -> str:
    result = RUNNER.invoke(cli_main.app, ["api-key", "create", "--client", client, "--role", role])
    assert result.exit_code == 0, result.output
    return result.stdout.removesuffix("\n")


def test_create_prints_the_key_once_and_no_other_command_shows_it(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_LOG_LEVEL", "DEBUG")
    result = RUNNER.invoke(cli_main.app, ["api-key", "create", "--client", "web", "--role", "hr"])
    assert result.exit_code == 0, result.output
    key = result.stdout.removesuffix("\n")
    match = KEY_FORMAT.fullmatch(key)
    assert match is not None
    secret = key.removeprefix(f"rag_{match[1]}_")
    assert secret not in result.stderr

    for arguments in (["list"], ["revoke", match[1]], ["revoke", match[1]], ["list"]):
        later = RUNNER.invoke(cli_main.app, ["api-key", *arguments])
        assert later.exit_code == 0, later.output
        assert secret not in later.output
        assert hashlib.sha256(key.encode()).hexdigest() not in later.output


def test_list_shows_each_key_and_its_state(workdir: Path) -> None:
    empty = RUNNER.invoke(cli_main.app, ["api-key", "list"])
    assert empty.exit_code == 0
    assert empty.stdout == "no API keys\n"
    assert not KEYS.exists()

    first, second = create("web", "viewer")[4:12], create("ops", "admin")[4:12]
    assert RUNNER.invoke(cli_main.app, ["api-key", "revoke", first]).exit_code == 0

    lines = RUNNER.invoke(cli_main.app, ["api-key", "list"]).stdout.splitlines()
    created = [item["created_at"][:19] for item in json.loads(KEYS.read_bytes())]
    assert lines == [
        f"{first} client=web role=viewer created={created[0]}+00:00 state=revoked",
        f"{second} client=ops role=admin created={created[1]}+00:00 state=active",
    ]


def test_the_keys_path_setting_is_used(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_API__KEYS_PATH", "other/keys.json")
    create("web", "viewer")
    assert (workdir / "other/keys.json").exists()
    assert not KEYS.exists()


@pytest.mark.parametrize(
    "arguments",
    [
        ["--client", "Bad Name", "--role", "viewer"],
        ["--client", "web", "--role", "root"],
        ["--client", "web"],
        ["--role", "viewer"],
    ],
)
def test_an_invalid_name_or_role_exits_2(workdir: Path, arguments: list[str]) -> None:
    result = RUNNER.invoke(cli_main.app, ["api-key", "create", *arguments])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert not KEYS.exists()


def test_an_invalid_configuration_exits_2(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_LOG_LEVEL", "INVALID")
    result = RUNNER.invoke(cli_main.app, ["api-key", "list"])
    assert result.exit_code == 2
    assert "Configuration:" in result.stderr


def test_revoking_an_unknown_id_exits_1_without_repeating_it(workdir: Path) -> None:
    key = create("web", "viewer")
    # A full key given by mistake must not reach the output.
    result = RUNNER.invoke(cli_main.app, ["api-key", "revoke", key])
    assert result.exit_code == 1
    assert "unknown key ID" in result.stderr
    assert key not in result.output


@pytest.mark.parametrize("arguments", COMMANDS.values(), ids=COMMANDS)
@pytest.mark.parametrize("damage", [*DAMAGED, "open-mode"])
def test_a_damaged_file_exits_1_and_is_not_rewritten(
    workdir: Path, damage: str, arguments: list[str]
) -> None:
    content = DAMAGED.get(damage, json.dumps([entry()]))
    write_keys(KEYS, content, 0o640 if damage == "open-mode" else 0o600)
    before = KEYS.read_bytes()
    result = RUNNER.invoke(cli_main.app, ["api-key", *arguments])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.startswith("FAIL ")
    assert KEYS.read_bytes() == before
