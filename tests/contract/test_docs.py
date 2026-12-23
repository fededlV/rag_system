"""The project documents are filled in and describe the current state (S7)."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLACEHOLDER = re.compile(r"<[^<>\n]+>")


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["docs/product-brief.md", "docs/adr/0001-stack.md", "GLOSSARY.md"])
def test_no_template_placeholder_remains(name: str) -> None:
    assert PLACEHOLDER.findall(read(name)) == []


def test_stack_decision_names_the_chosen_tools() -> None:
    text = read("docs/adr/0001-stack.md")

    assert [name for name in ("Python 3.12", "FastAPI", "Qdrant", "make") if name not in text] == []
    assert not re.search(r"`just`|\bjustfile\b|\bjust\b.*(runner|primary)", text, re.IGNORECASE)


def test_quickstart_ends_with_doctor() -> None:
    [block] = re.findall(r"^## Quickstart$.*?^```bash\n(.*?)^```$", read("README.md"), re.M | re.S)

    assert block.splitlines()[0] == "make setup"
    assert block.splitlines()[-1] == "make doctor"


@pytest.mark.parametrize("name", ["README.md", "AGENTS.md"])
def test_documents_do_not_say_that_nothing_runs(name: str) -> None:
    text = read(name).lower()

    assert "nothing to run" not in text
    assert "has not started" not in text
    assert "exit with an error until" not in text
    assert "stub" not in text
