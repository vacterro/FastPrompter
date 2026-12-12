"""Immutable reviewed-conflict snapshot (T-1503).

A durable conflict review shows two exact texts. The value the user confirms
must be THAT value, not whatever the mutable registry or accepted state holds
after the modal loop has returned. This module owns the small immutable record
and the digests that make an independent comparison possible.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass


def text_sha256(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8", "surrogatepass")).hexdigest()


def file_fingerprint(path: str) -> tuple[int, str]:
    """Return ``(size, sha256)`` for a recovery artifact.

    A missing or unreadable file is ``(0, "")``; the caller treats that as a
    mismatch whenever the reviewed snapshot named a real artifact.
    """
    try:
        size = os.path.getsize(path)
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 256), b""):
                digest.update(chunk)
        return int(size), digest.hexdigest()
    except (OSError, TypeError, ValueError):
        return 0, ""


def _norm(value):
    if isinstance(value, (list, tuple)):
        return tuple(_norm(item) for item in value)
    return value


def record_token(key: str, record) -> str:
    """Stable identity of one conflict-record generation.

    Every durable field the review depends on participates: coords, stable
    identity, profile, schema, remote/local/base content, base revision,
    evidence digest and recovery artifact path. A record whose base content
    changed describes a different generation and must not satisfy an older
    confirmation. Text fields are hashed so the seed stays bounded for large
    Silo documents. The token is reproducible from a record reloaded by a
    fresh process.
    """
    if not isinstance(record, dict):
        return ""
    seed = repr((
        str(key),
        _norm(record.get("coords")),
        _norm(record.get("identity")),
        str(record.get("profile_id", "")),
        str(record.get("schema_version", "")),
        text_sha256(str(record.get("remote_text", ""))),
        text_sha256(str(record.get("local_text", ""))),
        text_sha256(str(record.get("base_text", ""))),
        str(record.get("base_revision", "")),
        str(record.get("digest", "")),
        str(record.get("artifact", "")),
    ))
    return hashlib.sha256(seed.encode("utf-8", "surrogatepass")).hexdigest()


@dataclass(frozen=True)
class ConflictReviewSnapshot:
    """Exactly what the review displayed, plus what it was displayed against."""

    key: str
    profile_id: int
    category: str
    is_archive: bool
    slot: int
    silo_id: str
    identity: tuple
    title: str
    remote_text: str
    local_text: str
    remote_sha256: str
    local_sha256: str
    accepted_revision: int
    base_revision: int
    record_digest: str
    record_token: str
    artifact: str
    artifact_size: int
    artifact_sha256: str

    @property
    def coords(self) -> tuple:
        return (str(self.category), bool(self.is_archive), int(self.slot))

    def matches_record(self, record) -> bool:
        if not isinstance(record, dict):
            return False
        return (
            record_token(self.key, record) == self.record_token
            and str(record.get("remote_text", "")) == self.remote_text
            and str(record.get("local_text", "")) == self.local_text
        )

    def artifact_matches(self) -> bool:
        if not self.artifact:
            return True
        current = file_fingerprint(self.artifact)
        return current == (int(self.artifact_size), self.artifact_sha256)


def snapshot_from_record(key, record, *, profile_id, title="",
                         accepted_revision=None) -> ConflictReviewSnapshot | None:
    """Build a display snapshot from a stored record without touching Qt."""
    if not isinstance(record, dict):
        return None
    coords = record.get("coords")
    if not (isinstance(coords, (list, tuple)) and len(coords) == 3):
        return None
    try:
        category = str(coords[0])
        is_archive = bool(coords[1])
        slot = int(coords[2])
        profile = int(profile_id)
    except (TypeError, ValueError):
        return None
    if slot < 0:
        return None
    raw_identity = record.get("identity")
    identity = None
    if isinstance(raw_identity, (list, tuple)) and len(raw_identity) == 2:
        inner = raw_identity[1]
        if isinstance(inner, (list, tuple)) and len(inner) == 3:
            try:
                identity = (int(raw_identity[0]), (str(inner[0]),
                                                   bool(inner[1]),
                                                   str(inner[2])))
            except (TypeError, ValueError):
                identity = None
    if identity is None:
        identity = (profile, (category, is_archive, str(slot)))
    remote = str(record.get("remote_text", ""))
    local = str(record.get("local_text", ""))
    artifact = str(record.get("artifact") or "")
    size, digest = file_fingerprint(artifact) if artifact else (0, "")
    return ConflictReviewSnapshot(
        key=str(key),
        profile_id=profile,
        category=category,
        is_archive=is_archive,
        slot=slot,
        silo_id=str(identity[1][2]),
        identity=identity,
        title=str(title or ""),
        remote_text=remote,
        local_text=local,
        remote_sha256=text_sha256(remote),
        local_sha256=text_sha256(local),
        accepted_revision=int(accepted_revision or 0),
        base_revision=int(record.get("base_revision", 0) or 0),
        record_digest=str(record.get("digest") or ""),
        record_token=record_token(str(key), record),
        artifact=artifact,
        artifact_size=size,
        artifact_sha256=digest,
    )
