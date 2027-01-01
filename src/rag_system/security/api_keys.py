"""Local store of the API keys, each tied to one role.

The file holds SHA-256 digests, never the keys. A fast hash is enough, because each secret has 256
random bits (ADR-0007). A file that fails any check is rejected as a whole and never rewritten.
"""

import fcntl
import hashlib
import os
import re
import secrets
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
)

from rag_system.domain.errors import ApiKeyStoreError
from rag_system.domain.models import Role

CLIENT_PATTERN = r"[a-z0-9][a-z0-9-]{0,39}"


class ApiKey(BaseModel):
    """A stored key. It cannot be used to authenticate, because it has only the digest."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    key_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}$")]
    client: Annotated[str, StringConstraints(pattern=f"^{CLIENT_PATTERN}$")]
    role: Role
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$"), Field(repr=False)]
    created_at: AwareDatetime
    revoked_at: AwareDatetime | None

    @property
    def active(self) -> bool:
        return self.revoked_at is None


_KEYS = TypeAdapter(tuple[ApiKey, ...])


def digest(key: str) -> str:
    """Return the digest that the store keeps for a full key."""
    return hashlib.sha256(key.encode()).hexdigest()


class ApiKeyStore:
    """Reads and replaces the key file. Writers in any thread or process take turns."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> tuple[ApiKey, ...]:
        """Return every key, also the revoked ones. A missing file means that no key exists."""
        try:
            content = self._read()
        except FileNotFoundError:
            return ()
        except OSError as error:
            raise self._error(f"cannot read the file ({type(error).__name__})") from None
        try:
            keys = _KEYS.validate_json(content)
        except ValidationError:
            # The details of the error would quote the file.
            raise self._error("malformed content") from None
        if len({key.key_id for key in keys}) != len(keys):
            raise self._error("duplicate key ID")
        return keys

    def create(self, client: str, role: Role) -> str:
        """Store a new key and return it. It cannot be recovered later."""
        if not re.fullmatch(CLIENT_PATTERN, client):
            raise ValueError("invalid client name")
        with self._exclusive():
            keys = self.load()
            used = {key.key_id for key in keys}
            while (key_id := secrets.token_hex(4)) in used:
                pass
            full_key = f"rag_{key_id}_{secrets.token_urlsafe(32)}"
            new = ApiKey(
                key_id=key_id,
                client=client,
                role=role,
                sha256=digest(full_key),
                created_at=datetime.now(UTC),
                revoked_at=None,
            )
            self._replace((*keys, new))
        return full_key

    def revoke(self, key_id: str) -> bool:
        """Revoke a key for good, and return whether it exists. Repeating it changes nothing."""
        with self._exclusive():
            keys = self.load()
            found = next((key for key in keys if key.key_id == key_id), None)
            if found is None:
                return False
            if found.active:
                revoked = found.model_copy(update={"revoked_at": datetime.now(UTC)})
                self._replace(tuple(revoked if key is found else key for key in keys))
            return True

    def _read(self) -> bytes:
        # Without O_NONBLOCK, opening a FIFO would wait for a writer.
        descriptor = os.open(self._path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            # Checked on the open file, so that a replacement in between has no effect.
            mode = os.fstat(descriptor).st_mode
            if not stat.S_ISREG(mode):
                raise self._error("not a regular file")
            if stat.S_IMODE(mode) & 0o077:
                raise self._error("its group or others have permissions; the mode must be 0600")
            with open(descriptor, "rb", closefd=False) as file:
                return file.read()
        finally:
            os.close(descriptor)

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        """Hold the lock of the writers and report their file errors.

        The lock is on a separate file, because each write replaces the key file.
        """
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            lock = self._path.with_name(f"{self._path.name}.lock")
            descriptor = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                yield
            finally:
                os.close(descriptor)
        except OSError as error:
            raise self._error(f"cannot write the file ({type(error).__name__})") from None

    def _replace(self, keys: tuple[ApiKey, ...]) -> None:
        # `mkstemp` creates the file with the mode 0600.
        descriptor, name = tempfile.mkstemp(dir=self._path.parent, prefix=f"{self._path.name}.")
        temporary = Path(name)
        try:
            with open(descriptor, "wb") as file:
                file.write(_KEYS.dump_json(keys, indent=2) + b"\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self._path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        directory = os.open(self._path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def _error(self, cause: str) -> ApiKeyStoreError:
        return ApiKeyStoreError(f"{self._path}: {cause}")
