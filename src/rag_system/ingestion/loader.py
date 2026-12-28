"""Loads the Markdown documents of the corpus.

Every defect is reported at once, by path and cause, and the content is never quoted. A defect
in one document stops the whole run, because skipping it would remove it from the index.
"""

import hashlib
import os
import re
from pathlib import Path

from rag_system.domain.errors import CorpusError
from rag_system.domain.models import Document

_HEADING = re.compile(r"(#{1,3})(?:\s+(.*))?", re.DOTALL)


def parse_heading(line: str) -> tuple[int, str] | None:
    """Return the level and the text of a `#`, `##`, or `###` line, or `None` for others."""
    match = _HEADING.fullmatch(line)
    if match is None:
        return None
    return len(match[1]), (match[2] or "").strip()


def load_corpus(corpus_dir: Path) -> tuple[Document, ...]:
    """Return the documents ordered by `doc_id`, or raise `CorpusError` with every defect."""
    if corpus_dir.is_symlink():
        raise CorpusError(f"{corpus_dir}: symbolic link; use the path of the directory itself")
    if not corpus_dir.is_dir():
        raise CorpusError(f"{corpus_dir}: not an existing directory")

    problems: dict[str, str] = {}
    documents = []
    for path in _find_files(corpus_dir, problems):
        doc_id = path.relative_to(corpus_dir).as_posix()
        document = _read(path, doc_id)
        if isinstance(document, Document):
            documents.append(document)
        else:
            problems[doc_id] = document

    if problems:
        # A name that is not valid UTF-8 could not be printed as it is.
        lines = (f"{name}: {cause}" for name, cause in sorted(problems.items()))
        raise CorpusError("\n".join(lines).encode("utf-8", "backslashreplace").decode("utf-8"))
    if not documents:
        raise CorpusError(f"{corpus_dir}: the directory holds no `.md` file")
    return tuple(sorted(documents, key=lambda document: document.doc_id))


def _find_files(corpus_dir: Path, problems: dict[str, str]) -> list[Path]:
    """List the `.md` files without following links, and record what cannot be accepted."""

    def record(error: OSError) -> None:
        name = Path(os.fsdecode(error.filename)).relative_to(corpus_dir).as_posix()
        problems[name] = f"cannot be read ({type(error).__name__})"

    found = []
    for folder, folders, files in os.walk(corpus_dir, onerror=record, followlinks=False):
        for name in (*folders, *files):
            path = Path(folder, name)
            if path.is_symlink():
                problems[path.relative_to(corpus_dir).as_posix()] = "symbolic link"
            elif name in files and name.endswith(".md"):
                found.append(path)
    return found


def _read(path: Path, doc_id: str) -> Document | str:
    """Return the document, or the cause that makes it invalid."""
    # Opening a pipe would block.
    if not path.is_file():
        return "not a regular file"
    try:
        doc_id.encode("utf-8")
        content = path.read_bytes()
        text = content.decode("utf-8")
    except UnicodeEncodeError:
        return "the name is not valid UTF-8"
    except UnicodeDecodeError:
        return "the content is not valid UTF-8"
    except OSError as error:
        return f"cannot be read ({type(error).__name__})"

    lines = text.split("\n")
    if not lines[0].startswith("# "):
        return "the document does not start with a `# ` line"
    headings = [parse_heading(line) for line in lines]
    if any(heading is not None and not heading[1] for heading in headings):
        return "a heading without text"
    if not any(
        heading is None and line.strip() for heading, line in zip(headings, lines, strict=True)
    ):
        return "only headings and blank lines"
    return Document(doc_id=doc_id, text=text, content_hash=hashlib.sha256(content).hexdigest())
