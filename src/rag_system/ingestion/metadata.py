"""Assigns the access level of a document and extracts its descriptive fields.

The access level depends only on the top-level folder. A document outside the known folders is
an error, because any default level could publish it.
"""

import re
from datetime import date, datetime
from types import MappingProxyType

from rag_system.domain.errors import CorpusError
from rag_system.domain.models import AccessLevel, DocType, Document, DocumentMetadata
from rag_system.ingestion.loader import parse_heading

_FOLDERS = MappingProxyType(
    {
        "company": (DocType.COMPANY, AccessLevel.PUBLIC),
        "products": (DocType.PRODUCT, AccessLevel.PUBLIC),
        "contracts": (DocType.CONTRACT, AccessLevel.SALES),
        "employees": (DocType.EMPLOYEE, AccessLevel.HR_CONFIDENTIAL),
    }
)
PRODUCTS = (
    "Bizllm",
    "Carllm",
    "Claimllm",
    "Healthllm",
    "Homellm",
    "Lifellm",
    "Markellm",
    "Rellm",
)
_GENERIC_TITLES = frozenset({"HR Record"})

_PRODUCT = rf"(?P<product>{'|'.join(PRODUCTS)})(?:(?::| - ).*)?"
_PRODUCT_TITLE = re.compile(_PRODUCT)
_CONTRACT_TITLE = re.compile(rf"Contract with (?P<client>.+) for {_PRODUCT}")

# The first pattern that occurs decides, even if a placeholder follows it: a date of another
# kind would be a guess. Each one captures the text where the date must be.
_DATE_PLACES = (
    re.compile(r"\*\*Contract Date:\*\*(.*)"),
    re.compile(r"\*\*Effective Date:\*\*(.*)"),
    re.compile(r"\*\*Agreement Effective Date\*\*: This contract is effective as of(.*)"),
    re.compile(r"entered into as of(.*)"),
    re.compile(r"The effective date of this agreement is(.*)"),
)
_DATE = re.compile(
    r"\s*(?:\*\*)?(?:(?P<month>[A-Z][a-z]+) (?P<day>\d{1,2}), (?P<year>\d{4})"
    r"|this (?P<ordinal>\d{1,2})(?:st|nd|rd|th) day of (?P<month_year>[A-Z][a-z]+ \d{4}))\b"
)


def access_level_of(doc_id: str) -> AccessLevel:
    """Return the level that the ingestion assigns to this path, or raise `CorpusError`."""
    return _classify(doc_id)[1]


def extract_metadata(document: Document) -> DocumentMetadata:
    """Return the metadata. A descriptive field that cannot be extracted is `None`."""
    doc_type, access_level = _classify(document.doc_id)

    entity = product = contract_date = None
    match doc_type:
        case DocType.CONTRACT:
            entity, product = _parse_contract_title(document.text)
            contract_date = _find_contract_date(document.text)
        case DocType.EMPLOYEE:
            entity = _filled(_last_title(document.text))
        case DocType.PRODUCT:
            found = _PRODUCT_TITLE.fullmatch(_last_title(document.text))
            entity = product = found["product"] if found else None
        case DocType.COMPANY:
            pass
    return DocumentMetadata(
        doc_type=doc_type,
        access_level=access_level,
        entity=entity,
        product=product,
        contract_date=contract_date,
    )


def _classify(doc_id: str) -> tuple[DocType, AccessLevel]:
    folder, separator, _ = doc_id.partition("/")
    if not separator or folder not in _FOLDERS:
        known = ", ".join(_FOLDERS)
        raise CorpusError(f"{doc_id}: no access level; the known folders are {known}")
    return _FOLDERS[folder]


def _titles(text: str) -> list[str]:
    headings = map(parse_heading, text.split("\n"))
    return [heading[1] for heading in headings if heading is not None and heading[0] == 1]


def _last_title(text: str) -> str:
    # Some documents start with a generic title, such as `# HR Record`, before their own.
    return next(reversed(_titles(text)), "")


def _filled(name: str) -> str | None:
    """Discard an empty name, a generic title, and a placeholder such as `[Name]`."""
    if not name or name in _GENERIC_TITLES or "[" in name:
        return None
    return name


def _parse_contract_title(text: str) -> tuple[str | None, str | None]:
    for title in _titles(text):
        found = _CONTRACT_TITLE.fullmatch(title)
        if found:
            return _filled(found["client"]), found["product"]
    return None, None


def _find_contract_date(text: str) -> date | None:
    for place in _DATE_PLACES:
        found = place.search(text)
        if found:
            return _parse_date(found[1])
    return None


def _parse_date(text: str) -> date | None:
    found = _DATE.match(text)
    if found is None:
        return None
    if found["ordinal"]:
        written = f"{found['ordinal']} {found['month_year']}"
    else:
        written = f"{found['day']} {found['month']} {found['year']}"
    try:
        return datetime.strptime(written, "%d %B %Y").date()
    except ValueError:
        return None
