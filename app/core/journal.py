"""Single-instance, append-only recovery log for failed model settlements only.

Only complete, flushed failures are recoverable. A crash before the first write,
loss of the persistent directory and multiple gateway instances are not covered.
"""

import hashlib
import json
import os
import stat
import threading
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, NonNegativeInt


class Usage(BaseModel):
    # Explicit allowlist, not a dump of request/log state. key_id is a DB UUID, not a key.
    model_config = ConfigDict(strict=True, allow_inf_nan=False)

    request_id: str
    customer_id: UUID
    key_id: UUID
    upstream_request_id: str | None
    model: str
    sale_version_id: UUID | None = None
    cost_version_id: UUID | None = None
    channel_id: str | None = None
    sent_model: str | None = None
    config_revision: int | None = None
    upstream_model_reported: str | None
    stream: bool
    started_at: AwareDatetime
    finished_at: AwareDatetime
    outcome: str
    prompt_tokens: NonNegativeInt
    cached_tokens: NonNegativeInt
    completion_tokens: NonNegativeInt
    reasoning_tokens: NonNegativeInt | None
    usage_source: Literal["upstream", "estimated", "none"]
    price_input: Decimal
    price_cached: Decimal
    price_output: Decimal
    amount: Decimal
    cost_input: Decimal
    cost_cached: Decimal
    cost_output: Decimal
    cost_amount: Decimal
    needs_reconcile: bool


class Pending(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    charge_micro: NonNegativeInt
    usage: Usage


class Done(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    done: str


def _encode(record: Pending | Done) -> bytes:
    payload = record.model_dump_json().encode()
    checksum = hashlib.sha256(payload).hexdigest().encode()
    return b'{"sha256":"' + checksum + b'","record":' + payload + b"}\n"


def _decode(line: bytes) -> Pending | Done:
    if not line.endswith(b"\n"):
        raise ValueError("truncated record")
    # Hash the original bytes, independent of future serializer changes.
    header, _, payload = line[:-2].partition(b'","record":')
    digest = hashlib.sha256(payload).hexdigest().encode()
    if header != b'{"sha256":"' + digest or not line.endswith(b"}\n"):
        raise ValueError("checksum mismatch")
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("invalid record")
    cls = Done if "done" in data else Pending
    return cls.model_validate_json(payload)


class SettlementJournal:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()  # blocking IO runs in worker threads

    def _open(self, flags: int, *, inspect_only: bool = False) -> int:
        fd = os.open(self.path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                raise PermissionError("not a service-owned regular file")
            if not inspect_only and stat.S_IMODE(info.st_mode) != 0o600:
                os.fchmod(fd, 0o600)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def append(self, record: Pending | Done) -> None:
        line = _encode(record)
        with self._lock:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with os.fdopen(self._open(os.O_RDWR | os.O_APPEND | os.O_CREAT), "a+b") as file:
                if file.seek(0, os.SEEK_END):
                    file.seek(-1, os.SEEK_END)
                    if file.read(1) != b"\n":
                        # Never turn a torn but parseable tail into a valid settlement.
                        file.write(b"!\n")
                file.write(line)
                file.flush()
                os.fsync(file.fileno())
            directory = os.open(self.path.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    def load(self, *, inspect_only: bool = False) -> tuple[dict[str, Pending], list[int]]:
        pending: dict[str, Pending] = {}
        damaged: list[int] = []
        with self._lock:
            try:
                fd = self._open(os.O_RDONLY, inspect_only=inspect_only)
            except FileNotFoundError:
                if inspect_only:
                    raise
                return pending, damaged
            with os.fdopen(fd, "rb") as file:
                # Only append creates the log, so an existing empty file is suspect.
                if not os.fstat(fd).st_size:
                    damaged.append(1)
                for number, line in enumerate(file, 1):
                    try:
                        record = _decode(line)
                    except (ValueError, RecursionError):
                        damaged.append(number)
                        continue
                    if isinstance(record, Done):
                        pending.pop(record.done, None)
                    else:
                        pending[record.usage.request_id] = record
        return pending, damaged
