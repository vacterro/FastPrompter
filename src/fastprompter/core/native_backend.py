"""Reversible per-module backend selection for the RUST-001 migration.

The Python implementation stays canonical. This dispatcher only decides whether
a migrated pure function uses the optional native module:

``python`` (default)
    Python implementation only. The native module is never imported.
``shadow``
    Call both implementations, return the Python result, and record a bounded
    mismatch summary. Safe for pure functions only.
``rust``
    Return the native result. A missing module or native error falls back to
    Python and records why; the fallback is never silent.
``strict_rust``
    Return the native result. A missing module, native error, or input the
    native contract cannot represent raises; there is no fallback, so a green
    strict run cannot be a disguised Python run.

The mode is read from ``FASTPROMPTER_RUST_BACKEND`` on every dispatch, so
switching back is immediate and process-local. No persistent user setting is
changed in the first campaign. State-changing operations must never be
shadow-executed (this module refuses to be used for them by convention; the
hashtags and clipboard codecs are pure).

Runtime admission is explicit. A native module is usable only when it proves
the whole contract: the backend API, the Unicode data version (checked against
the running interpreter, never trusted from the module alone), a compatible
version, every required export, the ABI, the target architecture and OS, a
canonical build identity, and -- for a packaged release -- a release build
profile. Development and packaged release admission are deliberately different:
development tolerates a patch-level drift inside one major/minor line and an
unresolvable product version, while a packaged artifact must match the
application version exactly and fails closed when that independent identity is
unavailable (T-1553 Wave B1).

Diagnostics are exportable: every record is a bounded, structured object that
never contains the raw environment value, the raw exception text, a path, or
document content. Every value a native module supplies for its own metadata is
re-derived through a closed validator before it may appear in a record, an
admission snapshot or a status report; a rejected string stays rejected
(T-1553 Wave C). Invalid mode spellings are reduced to a small closed set of
reason codes.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sys
import threading
import unicodedata
from pathlib import Path

MODES = ("python", "shadow", "rust", "strict_rust")
DEFAULT_MODE = "python"
ENV = "FASTPROMPTER_RUST_BACKEND"
NATIVE_MODULE = "fastprompter_native"
BACKEND_API = 1
NATIVE_ABI = "abi3-py312"
NATIVE_IDENTITY_FILE = "_native_build_identity.json"
IDENTITY_SCHEMA = 1
MAX_RECORDS = 20
MAX_INVALID_MODE_CODES = 4

#: The exports the pure-function surface this dispatcher serves calls through.
#: Admission refuses a module that cannot answer the whole verified contract,
#: not merely the one function a caller happens to reach first.
REQUIRED_NATIVE_FUNCTIONS = (
    "extract_tags",
    "tags_in_line",
    "tag_at",
    "find_occurrences",
    "collect_all",
    "encode_cell",
    "encode_grid",
    "scan_shape",
    "decode_grid",
    "has_multiline_cell",
    "find_markdown_refs",
    "link_tokens_tokenize_block",
    "native_build_provenance",
    "silo_table_parse",
    "silo_region_table",
            "typecheck_find_unknown",
    "code_detection_detect_all",
    "silo_index_extract_plain_text",
    "silo_index_extract_priority",
    "silo_index_contains_absolute_local_path",
    "silo_bundle_sanitize",
    "silo_bundle_local_refs",
    "silo_bundle_selection_words",
    "qt_to_py",
    "text_word_count",
    "markdown_inline_mask",
    "convert_spans_py_to_qt",
    "unicode_data_version",
    "is_word_codepoint",
    "lower_text",
    "word_codepoints",
    "rich_preview_detect_syntax",
    "rich_preview_bbcode_html",
    "rich_preview_escape_and_linkify",
    "rich_preview_inline_markdown",
    "themes_clamp_byte",
    "themes_hex_to_rgb",
    "themes_blend_hex",
    "themes_header_tint",
    "themes_hex_to_rgba",
    "themes_scrollbar_qss",
    "themes_header_view_qss",
    "themes_control_surfaces_qss",
    "themes_generate_custom_theme",
    "timers_temperature_color",
    "timers_alarm_display",
    "timers_heal_bool",
    "timers_heal_int",
    "timers_heal_volume",
    "timers_heal_sound_rules",
    "timers_rule_matches",
    "timers_occurs_on_date",
    "timers_occurrences_in_month",
    "timers_month_markers",
    "timers_day_indices",
    "interval_window_probe",
    "path_safety_validate_component",
    "path_safety_fs_component",
    "path_safety_alloc_fs_names",
    "silo_export_drag_stem",
    "silo_export_title_from",
    "silo_presets_label_for",
    "shortcut_display_tooltip",
    "shortcut_display_value",
    "duration_parse_duration_secs",
    "duration_parse_when_parts",
    "duration_format_remaining",
    "limits_scan",
    "topbar_defaults",
    "topbar_range_for_width",
    "topbar_heal_breakpoints",
    "topbar_heal_row",
    "topbar_requested",
    "voice_store_parse_thresholds",
)

# Loader state machine. ``loading`` is observable but never reported as
# available; concurrent callers wait for the loader thread instead of
# returning a false None.
UNLOADED = "unloaded"
LOADING = "loading"
LOADED = "loaded"
FAILED = "failed"

_VERSION_RE = re.compile(r"\A(\d+)\.(\d+)\.(\d+)\Z")
_ARCH_ALIASES = {
    "amd64": "x86_64",
    "x86_64": "x86_64",
    "arm64": "aarch64",
    "aarch64": "aarch64",
    "x86": "x86",
    "i686": "x86",
}
_OS_ALIASES = {
    "win32": "windows",
    "cygwin": "windows",
    "linux": "linux",
    "darwin": "macos",
}
_ARCH_ALLOWED = frozenset(_ARCH_ALIASES.values())
_OS_ALLOWED = frozenset(_OS_ALIASES.values())
_PROFILES = frozenset({"release", "debug"})

# Closed validators for metadata a native module supplies about itself. A
# module that fails admission must never get its arbitrary string echoed into
# an exportable diagnostic (T-1553 Wave C).
_SAFE_VERSION_RE = re.compile(r"\A\d{1,3}(?:\.\d{1,3}){0,3}\Z")
_SAFE_NAME_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_.]{0,63}\Z")
_SAFE_BUILD_IDENTITY_RE = re.compile(r"\A[A-Za-z0-9._/-]{1,128}\Z")
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_SAFE_EXCEPTION_NAMES = frozenset({
    "ArithmeticError", "AssertionError", "AttributeError", "BaseException",
    "BufferError", "ConnectionError", "Exception", "FileNotFoundError",
    "IOError", "ImportError", "IndexError", "KeyError", "LookupError",
    "MemoryError", "ModuleNotFoundError", "NameError", "NotImplementedError",
    "OSError", "OverflowError", "PermissionError", "RecursionError",
    "ReferenceError", "RuntimeError", "StopIteration", "SystemError",
    "TimeoutError", "TypeError", "UnicodeDecodeError", "UnicodeEncodeError",
    "UnicodeError", "ValueError", "ZeroDivisionError",
})

_COND = threading.Condition()
_NATIVE = None
_LOAD_STATE = UNLOADED
_LOAD_ERROR: dict | None = None
_LOADING_THREAD: int | None = None
_ADMISSION: dict | None = None
_NATIVE_FILE: str | None = None
_FALLBACKS: list[dict] = []
_MISMATCHES: list[dict] = []
_INVALID_MODES: dict[str, int] = {}
_INVALID_MODE_TOTAL = 0
_RECEIPTS: dict[str, dict[str, int]] = {}


class NativeBackendUnavailable(RuntimeError):
    """STRICT_RUST was requested but the verified native module is unusable."""


class NativeInputUnsupported(NativeBackendUnavailable):
    """STRICT_RUST received input the native binding cannot represent.

    Ordinary ``python``/``shadow``/``rust`` modes keep the historical
    behaviour (the Python implementation handles the call). Only the strict
    verification mode refuses, because a Python-only execution must never be
    counted as native coverage.
    """

    def __init__(self, function: str, reason: str, record: dict) -> None:
        super().__init__(f"{function}: {reason}; strict Rust mode refuses fallback")
        self.function = function
        self.reason = reason
        self.record = record


def requested_mode() -> str:
    """The raw environment value (never validated)."""
    return os.environ.get(ENV, DEFAULT_MODE)


def _invalid_mode_code(raw: str) -> str:
    """A closed reason code for one rejected spelling. Never the spelling."""
    if not raw:
        return "empty"
    if len(raw) > 64:
        return "too_long"
    if not re.fullmatch(r"[a-z0-9_]+", raw):
        return "non_token"
    return "unknown"


def _note_invalid_mode(code: str) -> None:
    """Count one rejected spelling under a bounded, non-reversible label."""
    global _INVALID_MODE_TOTAL
    with _COND:
        _INVALID_MODE_TOTAL += 1
        if code in _INVALID_MODES:
            _INVALID_MODES[code] = _INVALID_MODES.get(code, 0) + 1
        elif len(_INVALID_MODES) < MAX_INVALID_MODE_CODES:
            _INVALID_MODES[code] = 1


def mode() -> str:
    """The effective mode. An unknown value resolves to ``python`` and is noted."""
    raw = (requested_mode() or "").strip().lower().replace("-", "_")
    if raw in MODES:
        return raw
    _note_invalid_mode(_invalid_mode_code(raw))
    return DEFAULT_MODE


def set_mode(value: str) -> None:
    """Test/tool helper: set the environment mode without touching settings."""
    os.environ[ENV] = value


def _bump(function: str, outcome: str) -> None:
    with _COND:
        entry = _RECEIPTS.setdefault(function, {})
        entry[outcome] = entry.get(outcome, 0) + 1


def _record(bucket: list[dict], entry: dict) -> None:
    with _COND:
        if len(bucket) >= MAX_RECORDS:
            return
        bucket.append(entry)


def _safe_version(value) -> str | None:
    """A bounded version-shaped value, or None.

    A version-shaped string is a known-safe diagnostic fact (Unicode and
    extension versions). Anything else -- a path, a marker, an arbitrary
    message -- is refused here and only its shape label may be exported.
    """
    if type(value) is not str:
        return None
    text = value.strip()
    if _SAFE_VERSION_RE.fullmatch(text):
        return text
    return None


def _version_shape(value) -> str:
    """One closed shape label for a rejected version-like field."""
    if value is None:
        return "absent"
    if type(value) is not str:
        return "non_text"
    text = value.strip()
    if not text:
        return "empty"
    if len(text) > 32:
        return "too_long"
    return "not_version"


def _safe_name(value) -> str | None:
    """A closed identifier-shaped name, or None."""
    if type(value) is not str or not _SAFE_NAME_RE.fullmatch(value):
        return None
    return value


def _safe_choice(value, allowed: frozenset) -> str:
    """A member of a closed vocabulary, else the ``invalid`` marker."""
    if type(value) is str and value in allowed:
        return value
    return "invalid"


def _safe_exception_name(exc: BaseException) -> str:
    """A closed category for an exception type.

    ``type(exc).__name__`` is module-controlled and can be synthesized from
    arbitrary text, so only builtin exception names may leave the process.
    """
    name = type(exc).__name__
    if type(name) is str and name in _SAFE_EXCEPTION_NAMES:
        return name
    return "other"


def _failure(category: str, exc: BaseException | None = None,
             **fields) -> dict:
    """One privacy-safe failure record.

    Only the exception TYPE is retained. The message, its length and even a
    digest of it are deliberately absent: a short message digest is a partial
    oracle over exactly the text this record exists to keep out of exports.
    XIV §8: for ModuleNotFoundError exactly one derived boolean may be
    retained -- whether ``exc.name`` IS the top-level native module.
    The name itself (which may be an unrelated dependency) is never
    stored: the comparison happens here, the boolean is the only
    survivor.
    """
    record: dict = {"category": category}
    if exc is not None:
        record["exception"] = _safe_exception_name(exc)
        if isinstance(exc, ModuleNotFoundError):
            record["names_native_module"] = (
                getattr(exc, "name", None) == NATIVE_MODULE)
    record.update(fields)
    return record


def _reason_text(record: dict | None) -> str:
    if not record:
        return "native module unavailable"
    parts = [str(record.get("category", "native module unavailable"))]
    if record.get("exception"):
        parts.append(str(record["exception"]))
    return " ".join(parts)


def _api_metadata(value) -> dict:
    """Describe an incompatible BACKEND_API without trusting its repr.

    A Python int is unbounded in size, so only a small in-range value may be
    echoed; a class name is module-controlled, so it must pass the identifier
    validator before it is exported.
    """
    if type(value) is int:
        if -1000 <= value <= 1000:
            return {"observed": value, "observed_type": "int"}
        return {"observed_type": "int_out_of_range"}
    name = _safe_name(type(value).__name__)
    return {"observed_type": name if name is not None else "other"}


def _platform_arch() -> str | None:
    return _ARCH_ALIASES.get(platform.machine().strip().lower())


def _platform_os() -> str | None:
    return _OS_ALIASES.get(sys.platform.split("-", 1)[0].strip().lower())


def _is_packaged() -> bool:
    """True inside a compiled/frozen application, never in a source checkout."""
    if globals().get("__compiled__"):
        return True
    return bool(getattr(sys, "frozen", False))


def _manifest_product_version() -> str | None:
    """The product version the trusted build pipeline recorded, if readable."""
    try:
        data = json.loads(_identity_manifest_path().read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return _safe_version(data.get("product_version"))


def _app_version() -> str | None:
    """The application version from metadata or the repository VERSION file.

    This is the independent side of the compatibility check: the extension's
    self-reported version is compared against it rather than believed. A
    packaged onefile build may carry neither dist metadata nor VERSION, so the
    build manifest -- written from VERSION by the trusted pipeline, never by
    the extension -- is the packaged fallback (T-1553 Wave B2).
    """
    try:
        from importlib import metadata

        value = str(metadata.version("fastprompter")).strip()
        if _VERSION_RE.fullmatch(value):
            return value
    except Exception:                                    # noqa: BLE001
        pass
    try:
        here = Path(__file__).resolve()
        for parent in list(here.parents)[:5]:
            candidate = parent / "VERSION"
            if candidate.is_file():
                value = candidate.read_text(encoding="utf-8").strip()
                if _VERSION_RE.fullmatch(value):
                    return value
                break
    except Exception:                                    # noqa: BLE001
        pass
    if _is_packaged():
        return _manifest_product_version()
    return None


def _expected_build_identity(version: str, unicode_version: str, arch: str,
                             os_name: str, profile: str) -> str:
    return (f"fastprompter-native/{version}/api{BACKEND_API}/"
            f"u{unicode_version}/{arch}-{os_name}/{profile}")


def toolchain_identity_id(toolchain: dict) -> str:
    """The compact toolchain identity embedded by the native build wrapper.

    One format authority: the generator writes it into the manifest and the
    extension embeds the same string at compile time, so runtime comparison is
    an exact string match (T-1555 Wave A).
    """
    return "|".join(str(toolchain.get(key, "")) for key in
                    ("rustc", "commit", "host", "channel"))


def _safe_provenance(module) -> tuple[str, str, str, str] | None:
    """The artifact's embedded provenance, validated as a closed tuple."""
    getter = getattr(module, "native_build_provenance", None)
    if not callable(getter):
        return None
    try:
        value = getter()
    except Exception:                                    # noqa: BLE001
        return None
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        return None
    if not all(type(part) is str for part in value):
        return None
    return tuple(value)  # type: ignore[return-value]


def _validate_native(module) -> dict | None:
    """The whole admission contract, or one privacy-safe rejection record."""
    api = getattr(module, "BACKEND_API", None)
    if type(api) is not int or api != BACKEND_API:
        return _failure("api_mismatch", expected_api=BACKEND_API,
                        **_api_metadata(api))

    unicode_version = getattr(module, "UNICODE_DATA_VERSION", None)
    if not isinstance(unicode_version, str) or not unicode_version:
        return _failure("unicode_metadata_missing")
    active_unicode = unicodedata.unidata_version
    if unicode_version != active_unicode:
        fields: dict = {"interpreter_unicode": active_unicode}
        observed = _safe_version(unicode_version)
        if observed is not None:
            fields["extension_unicode"] = observed
        else:
            fields["extension_unicode_shape"] = _version_shape(unicode_version)
        return _failure("unicode_data_mismatch", **fields)

    version = getattr(module, "__version__", None)
    version_text = version.strip() if isinstance(version, str) else ""
    if not _VERSION_RE.fullmatch(version_text):
        return _failure("version_invalid")

    abi = getattr(module, "NATIVE_ABI", None)
    if abi != NATIVE_ABI:
        return _failure("abi_mismatch", expected_abi=NATIVE_ABI)
    if sys.implementation.name != "cpython" or sys.version_info < (3, 12):
        return _failure("abi_mismatch", expected_abi=NATIVE_ABI,
                        interpreter=f"{sys.implementation.name}-"
                                    f"{sys.version_info.major}."
                                    f"{sys.version_info.minor}")

    arch = getattr(module, "TARGET_ARCH", None)
    expected_arch = _platform_arch()
    if arch != expected_arch:
        return _failure("arch_mismatch", expected_arch=expected_arch)
    os_name = getattr(module, "TARGET_OS", None)
    expected_os = _platform_os()
    if os_name != expected_os:
        return _failure("os_mismatch", expected_os=expected_os)

    profile = getattr(module, "BUILD_PROFILE", None)
    if profile not in _PROFILES:
        return _failure("build_profile_invalid")

    missing = [name for name in REQUIRED_NATIVE_FUNCTIONS
               if not callable(getattr(module, name, None))]
    if missing:
        return _failure("missing_exports", missing_count=len(missing),
                        missing_names=missing[:8])

    identity = getattr(module, "BUILD_IDENTITY", None)
    expected_identity = _expected_build_identity(
        version_text, unicode_version, str(arch), str(os_name), profile)
    if not isinstance(identity, str) or identity != expected_identity:
        return _failure("build_identity_mismatch")

    packaged = _is_packaged()
    app_version = _app_version()
    if packaged and not app_version:
        # T-1553 Wave B1: fail closed. A packaged artifact may not be admitted
        # when the product identity cannot be established independently of the
        # extension's own metadata. A source checkout keeps the explicit
        # development tolerance below.
        return _failure("application_version_missing")
    if app_version:
        want = app_version.split(".")
        got = version_text.split(".")
        if packaged:
            if version_text != app_version:
                return _failure("version_incompatible", required="exact")
        elif want[:2] != got[:2]:
            return _failure("version_incompatible", required="major_minor")
    if packaged and profile != "release":
        return _failure("release_profile_required")
    return None


def _admission_snapshot(module) -> dict:
    """Exportable admission facts for ``status()`` (no user content).

    Every value is re-derived through the same closed validators admission
    used, so a future ordering mistake cannot export an arbitrary string the
    module chose for itself (T-1553 Wave C).
    """
    version = _safe_version(getattr(module, "__version__", None))
    unicode_version = _safe_version(
        getattr(module, "UNICODE_DATA_VERSION", None))
    arch = _safe_choice(getattr(module, "TARGET_ARCH", None), _ARCH_ALLOWED)
    os_name = _safe_choice(getattr(module, "TARGET_OS", None), _OS_ALLOWED)
    profile = _safe_choice(getattr(module, "BUILD_PROFILE", None), _PROFILES)
    api = getattr(module, "BACKEND_API", None)
    identity = getattr(module, "BUILD_IDENTITY", None)
    if ("invalid" not in (arch, os_name, profile)
            and version is not None and unicode_version is not None):
        expected_identity = _expected_build_identity(
            version, unicode_version, arch, os_name, profile)
    else:
        expected_identity = None
    if not (type(identity) is str
            and _SAFE_BUILD_IDENTITY_RE.fullmatch(identity)
            and identity == expected_identity):
        identity = "invalid"
    return {
        "packaged": _is_packaged(),
        "app_version": _safe_version(_app_version()),
        "native_version": version if version is not None else "invalid",
        "backend_api": (api if type(api) is int and -1000 <= api <= 1000
                        else "invalid"),
        "unicode_data_version": (unicode_version if unicode_version is not None
                                 else "invalid"),
        "native_abi": (NATIVE_ABI
                       if getattr(module, "NATIVE_ABI", None) == NATIVE_ABI
                       else "invalid"),
        "target_arch": arch,
        "target_os": os_name,
        "build_profile": profile,
        "build_identity": identity,
        "artifact_identity": ("verified" if _is_packaged()
                              else "development"),
    }


def _extension_file(module) -> str | None:
    """The binary behind a package wrapper, when the module is a package."""
    name = getattr(module, "__name__", NATIVE_MODULE)
    leaf = name.rsplit(".", 1)[-1]
    submodule = sys.modules.get(f"{name}.{leaf}")
    if submodule is not None:
        path = getattr(submodule, "__file__", None)
        if path:
            return str(path)
    path = getattr(module, "__file__", None)
    return str(path) if path else None


def _file_digest(path: str | None) -> str | None:
    if not path:
        return None
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


# --- T-1553 Wave B2: exact packaged build binding ------------------------
#
# The nominal BUILD_IDENTITY string repeats in every build of one product
# version. The manifest written by the trusted build pipeline adds the two
# facts the runtime cannot invent: the exact Rust source/Cargo.lock identity
# the artifact was built from, and the artifact digest itself. Packaged
# admission verifies the manifest against independent runtime facts and the
# extension file on disk BEFORE importing it, then again after import against
# the file the loader actually used.
#
# Trust boundary: the manifest lives beside the package inside the same
# distribution, so it detects a drifted or swapped extension and binds the
# build inputs for release evidence. It is authentication, not a signature:
# an attacker who can rewrite the whole distribution can rewrite the manifest
# too. The signed release artifact and its published digest remain the
# authority above this check, and Python extension import executes code, so a
# post-import check can only refuse to USE a module, not undo its import.

def _identity_manifest_path() -> Path:
    """The build-pipeline manifest bundled beside the ``fastprompter`` package."""
    return Path(__file__).resolve().parents[1] / NATIVE_IDENTITY_FILE


def _locate_native_binary() -> Path | None:
    """Locate the extension file behind the optional module WITHOUT importing it.

    ``find_spec`` resolves the top-level module only. When maturin installs a
    package wrapper (``fastprompter_native/__init__.py``), the binary is the
    leaf extension inside that directory; the wrapper's ``__init__`` is never
    executed here.

    Nuitka onefile reports the package as a compiled module whose
    ``__init__.py`` is virtual (no file on disk) and whose
    ``submodule_search_locations`` is empty before import. The extracted
    ``.pyd`` still sits in the virtual origin's parent directory, so that
    directory is scanned too; an unreadable virtual origin is therefore not
    mistaken for a missing artifact (V16 Wave B).
    """
    import importlib.machinery
    import importlib.util

    status, path = _locate_native_binary_result()
    if status == LOCATION_PRESENT:
        return path
    if status == LOCATION_ABSENT:
        return None
    # ERROR/AMBIGUOUS: fail closed. Returning None here would let the
    # caller read a locator failure as proven absence and degrade a
    # strict run to Python (XV §3). Signal presence-without-identity:
    # callers that only distinguish present/absent refuse correctly,
    # and identity checks on an unusable path fail their own way.
    return Path("<native-locator-error>")


# Location outcomes for ``_locate_native_binary_result`` (XV §3). Only
# ``LOCATION_ABSENT`` -- positively established by find_spec returning
# None AND an exhaustive, error-free directory sweep finding nothing --
# may qualify for the packaged python-only fallback. A locator
# EXCEPTION is ``LOCATION_ERROR``; a spec that exists but yields no
# locatable artifact and no error is ``LOCATION_AMBIGUOUS`` (a broken
# namespace/virtual wrapper, never proven absence).
LOCATION_PRESENT = "present"
LOCATION_ABSENT = "absent"
LOCATION_ERROR = "error"
LOCATION_AMBIGUOUS = "ambiguous"


def _locate_native_binary_result() -> tuple[str, Path | None]:
    """Locate the extension, reporting HOW the answer was established.

    Returns ``(status, path)`` where ``path`` is set only for
    ``LOCATION_PRESENT`` and keeps the artifact identity separate from
    the location status. This is the XV §3 repair: the old locator
    collapsed ``find_spec`` exceptions (ValueError from a broken
    namespace package, ImportError from a parent package) and
    directory-read failures into the same ``None`` that genuine
    absence produces, so ``strict_rust`` degraded to Python on
    evidence collected from nobody.
    """
    import importlib.machinery
    import importlib.util

    try:
        spec = importlib.util.find_spec(NATIVE_MODULE)
    except Exception:                                    # noqa: BLE001
        return LOCATION_ERROR, None
    if spec is None:
        return LOCATION_ABSENT, None
    try:
        origin = spec.origin
        origin_path = Path(origin) if origin else None
        suffixes = tuple(importlib.machinery.EXTENSION_SUFFIXES) + (
            ".pyd", ".so", ".dylib")
        if origin_path is not None and str(origin_path).endswith(suffixes):
            return LOCATION_PRESENT, origin_path
        locations = [Path(location)
                     for location in (spec.submodule_search_locations or [])]
        if origin_path is not None and origin_path.parent not in locations:
            locations.append(origin_path.parent)
        leaf = NATIVE_MODULE.rsplit(".", 1)[-1]
        for directory in locations:
            for suffix in importlib.machinery.EXTENSION_SUFFIXES:
                candidate = directory / f"{leaf}{suffix}"
                if candidate.is_file():
                    return LOCATION_PRESENT, candidate
            for candidate in sorted(directory.glob(f"{leaf}.*")):
                if candidate.suffix in (".pyd", ".so", ".dylib"):
                    return LOCATION_PRESENT, candidate
        if origin_path is not None and origin_path.is_file():
            return LOCATION_PRESENT, origin_path
    except Exception:                                    # noqa: BLE001
        return LOCATION_ERROR, None
    # A spec exists (a module is importable in principle) but no
    # artifact could be located and nothing raised: broken namespace
    # or virtual wrapper. Present-in-principle, identity unknown --
    # AMBIGUOUS, never ABSENT.
    return LOCATION_AMBIGUOUS, None


def _read_identity_manifest() -> tuple[dict | None, dict | None]:
    """Read the app-owned manifest. Never echo its bytes on failure."""
    path = _identity_manifest_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, _failure("native_identity_missing")
    except (OSError, UnicodeDecodeError, ValueError):
        return None, _failure("native_identity_invalid")
    if not isinstance(data, dict):
        return None, _failure("native_identity_invalid")
    if data.get("schema_version") != IDENTITY_SCHEMA:
        return None, _failure("native_identity_mismatch", field="schema_version")
    return data, None


def _manifest_text_ok(value, limit: int) -> bool:
    return (type(value) is str and 0 < len(value) <= limit
            and value.isprintable())


def _verify_packaged_identity(*, app_version: str | None,
                              binary_path) -> tuple[dict | None, dict | None]:
    """Verify the manifest against independent facts and the artifact bytes."""
    if app_version is None:
        return None, _failure("application_version_missing")
    manifest, error = _read_identity_manifest()
    if error is not None:
        return None, error
    checks = (
        ("product_version", app_version),
        ("native_version", app_version),
        ("backend_api", BACKEND_API),
        ("unicode_data_version", unicodedata.unidata_version),
        ("native_abi", NATIVE_ABI),
        ("target_arch", _platform_arch()),
        ("target_os", _platform_os()),
        ("build_profile", "release"),
        ("native_module", NATIVE_MODULE),
    )
    for field, expected in checks:
        if manifest.get(field) != expected:
            return None, _failure("native_identity_mismatch", field=field)
    for field in ("native_artifact_sha256", "rust_sources_sha256",
                  "cargo_lock_sha256"):
        value = manifest.get(field)
        if type(value) is not str or not _HEX64_RE.fullmatch(value):
            return None, _failure("native_identity_invalid", field=field)
    toolchain = manifest.get("toolchain")
    binding = manifest.get("python_binding")
    if not isinstance(toolchain, dict) or not isinstance(binding, dict):
        return None, _failure("native_identity_invalid", field="build_inputs")
    for key in ("rustc", "commit", "host", "channel"):
        if not _manifest_text_ok(toolchain.get(key), 160):
            return None, _failure("native_identity_invalid", field="toolchain")
    toolchain_id = manifest.get("toolchain_id")
    if (not _manifest_text_ok(toolchain_id, 256)
            or toolchain_id != toolchain_identity_id(toolchain)):
        return None, _failure("native_identity_invalid", field="toolchain_id")
    for key in ("name", "version", "abi"):
        if not _manifest_text_ok(binding.get(key), 80):
            return None, _failure("native_identity_invalid",
                                  field="python_binding")
    actual = _file_digest(str(binary_path)) if binary_path else None
    if actual is None:
        return None, _failure("native_artifact_unreadable")
    if actual != manifest["native_artifact_sha256"]:
        return None, _failure("native_digest_mismatch")
    return manifest, None


def _preimport_identity_error() -> dict | None:
    """The best-effort pre-import check. Packaged only; dev is explicit."""
    if not _is_packaged():
        return None
    app_version = _safe_version(_app_version())
    if app_version is None:
        return _failure("application_version_missing")
    binary = _locate_native_binary()
    if binary is None:
        # A Python-only packaged build has no extension to bind; the ordinary
        # import path reports the absence and dispatch keeps the Python route.
        return None
    _manifest, error = _verify_packaged_identity(
        app_version=app_version, binary_path=binary)
    return error


def _postimport_identity_error(module) -> dict | None:
    """Re-verify the loaded file AND its compile-time provenance.

    The manifest binds the artifact digest and the independently recomputed
    source identity. The extension also embeds the source/Cargo.lock/toolchain
    identity that was frozen when it was compiled; a stale binary can therefore
    not be repackaged under a freshly recomputed fingerprint (T-1555 Wave A).
    """
    if not _is_packaged():
        return None
    manifest, error = _verify_packaged_identity(
        app_version=_safe_version(_app_version()),
        binary_path=_extension_file(module))
    if error is not None:
        return error
    provenance = _safe_provenance(module)
    if provenance is None:
        return _failure("native_provenance_missing")
    source, cargo_lock, toolchain_id, profile = provenance
    if (source != manifest["rust_sources_sha256"]
            or cargo_lock != manifest["cargo_lock_sha256"]
            or toolchain_id != manifest["toolchain_id"]
            or profile != manifest["build_profile"]):
        return _failure("native_provenance_mismatch")
    return None


def load_native():
    """Import and admit the optional native module, or return None.

    A failed import is cached with a privacy-safe reason; the Python-only build
    never notices. Concurrent callers wait on the same initialization instead
    of observing a half-initialized state: only the loader thread imports, and
    ``_LOAD_STATE`` becomes ``loaded``/``failed`` before the condition is
    notified.
    """
    global _NATIVE, _LOAD_STATE, _LOAD_ERROR, _LOADING_THREAD, _ADMISSION
    global _NATIVE_FILE
    with _COND:
        if _LOAD_STATE == LOADED:
            return _NATIVE
        if _LOAD_STATE == FAILED:
            return None
        if _LOAD_STATE == LOADING:
            if _LOADING_THREAD == threading.get_ident():
                # Re-entrant import (the module itself dispatches): waiting on
                # ourselves would deadlock, so report "not ready".
                return None
            _COND.wait_for(lambda: _LOAD_STATE != LOADING)
            return _NATIVE
        _LOAD_STATE = LOADING
        _LOADING_THREAD = threading.get_ident()

    module = None
    error: dict | None = None
    admission: dict | None = None
    native_file: str | None = None
    try:
        import importlib

        error = _preimport_identity_error()
        if error is None:
            module = importlib.import_module(NATIVE_MODULE)
            error = _validate_native(module)
        if error is None:
            error = _postimport_identity_error(module)
        if error is None:
            admission = _admission_snapshot(module)
            native_file = _extension_file(module)
    except Exception as exc:                            # noqa: BLE001
        module = None
        error = _failure("import_error", exc)
    finally:
        with _COND:
            if error is None and module is not None:
                _NATIVE = module
                _LOAD_STATE = LOADED
                _LOAD_ERROR = None
                _ADMISSION = admission
                _NATIVE_FILE = native_file
            else:
                _NATIVE = None
                _LOAD_STATE = FAILED
                _LOAD_ERROR = error or _failure("import_error")
                _ADMISSION = None
                _NATIVE_FILE = None
            _LOADING_THREAD = None
            _COND.notify_all()
    return _NATIVE


def reload_native() -> None:
    """Forget the cached import (tests/tools after installing an extension)."""
    global _NATIVE, _LOAD_STATE, _LOAD_ERROR, _LOADING_THREAD, _ADMISSION
    global _NATIVE_FILE
    with _COND:
        if _LOAD_STATE == LOADING and _LOADING_THREAD != threading.get_ident():
            _COND.wait_for(lambda: _LOAD_STATE != LOADING)
        _NATIVE = None
        _LOAD_STATE = UNLOADED
        _LOAD_ERROR = None
        _ADMISSION = None
        _NATIVE_FILE = None
        _LOADING_THREAD = None


def load_state() -> str:
    """Truthful loader state: unloaded | loading | loaded | failed."""
    with _COND:
        return _LOAD_STATE


def _summary(value) -> dict:
    """Type/length only: never record user document content."""
    return {"type": type(value).__name__,
            "length": len(value) if hasattr(value, "__len__") else None}



def _is_top_level_module_absence(error: dict) -> bool:
    """True only when the failure IS absence of the top-level module.

    ``import_error`` alone is too broad (XIII §7): a RuntimeError from
    native initialization, a DLL load failure (ImportError/OSError from
    a present-but-unloadable artifact), or a missing dependency of an
    existing wrapper package all land in that category. Only a
    ``ModuleNotFoundError`` naming ``fastprompter_native`` itself proves
    the module does not exist; the exception type is the only signal we
    retain, and it is also the only one we trust.
    """
    if error.get("category") != "import_error":
        return False
    if error.get("exception") != "ModuleNotFoundError":
        return False
    # XIV §8: the name check is load-bearing. A ModuleNotFoundError for
    # an unrelated dependency (or a submodule of a present package)
    # previously degraded exactly like genuine absence whenever the
    # locator ALSO returned None. Only the derived boolean survives in
    # the record (see _failure): names_native_module must be True --
    # recorded records predating the field (None) refuse, fail-closed.
    if error.get("names_native_module") is not True:
        return False
    # Conjunctively with the locator (checked by the caller): no
    # locatable binary at all. A wrapper package directory without a
    # leaf binary still locates as a directory spec -- treat a located
    # PATH (file or directory) as present, None as absent.
    return True


def _packaged_native_absent() -> bool:
    """True only for a packaged build that shipped no extension at all.

    The conjunction is deliberate: packaged context, a top-level
    ModuleNotFoundError for the native module itself, and no locatable
    binary. A binary that exists but failed admission/provenance is
    present-but-refusing (returns False, strict still raises), and so is
    every non-absence import failure: initialization RuntimeError, DLL
    load failure, missing dependency of a present wrapper, locator
    failure. Absence may degrade under strict_rust; failure may not.
    """
    if not _is_packaged():
        return False
    if not _is_top_level_module_absence(_LOAD_ERROR or {}):
        return False
    try:
        # XV §3: only POSITIVELY ESTABLISHED absence qualifies -- a
        # find_spec that returned None. ERROR and AMBIGUOUS both mean
        # "we could not prove there is no artifact", so strict refuses.
        status, _path = _locate_native_binary_result()
        return status == LOCATION_ABSENT
    except Exception:                                    # noqa: BLE001
        return False

def dispatch_to_python(function: str, python_call, reason: str):
    """Intentional Python routing (Adoption Policy 2.0, T-1598).

    For public paths whose measured speedup does not justify native
    execution the wrapper routes HERE instead of ``dispatch``: every mode
    runs the canon and records ``python_intentional`` (never a fallback,
    never a mismatch — Python was CHOSEN, not failed over to). A
    deliberately Python-owned operation must never crash the hybrid GUI,
    including under ``strict_rust``: strictness applies to functions that
    CLAIM native execution (``dispatch`` probes), not to routing decisions
    that never claimed it. Direct Rust kernels stay covered by the parity
    suites through their native exports, and ``native_execution_count``
    stays honest because these calls never bump ``native``.
    """
    selected = mode()
    if selected == "python":
        _bump(function, "python")
    else:
        _bump(function, "python_intentional")
    return python_call()


def dispatch(function: str, python_call, native_call,
             unsupported_reason: str | None = None,
             unsupported_probe=None):
    """Run one pure function under the selected backend.

    ``unsupported_reason`` marks a call whose arguments the native contract
    cannot represent; ``unsupported_probe`` supplies that classification
    lazily, so the python route never pays for or observes it. Ordinary modes
    run the Python implementation (recording the classification);
    ``strict_rust`` raises :class:`NativeInputUnsupported` so verification can
    never silently count Python as native coverage.
    """
    selected = mode()
    if selected == "python":
        _bump(function, "python")
        return python_call()
    if unsupported_reason is None and unsupported_probe is not None:
        unsupported_reason = unsupported_probe()
    if unsupported_reason is not None:
        record = _failure("unsupported_input", reason=unsupported_reason)
        if selected == "strict_rust":
            _bump(function, "refused")
            raise NativeInputUnsupported(function, unsupported_reason, record)
        _record(_FALLBACKS, {"function": function, **record})
        _bump(function, "unsupported_python")
        return python_call()
    native = load_native()
    if native is None:
        reason = _reason_text(_LOAD_ERROR)
        # T-1605: a PACKAGED python-only build under an inherited strict
        # environment must start (operator crash x2 at first dispatch).
        # Absence at admission is a build fact, not an environment
        # failure: degrade with a recorded fallback and never claim
        # native. Dev/source strict keeps refusing -- it is the
        # verification probe's backbone -- and so does every
        # present-but-refusing failure (version/admission/provenance).
        if selected == "strict_rust" and not _packaged_native_absent():
            _bump(function, "refused")
            raise NativeBackendUnavailable(
                f"{function}: {reason}; strict Rust mode refuses fallback")
        _record(_FALLBACKS, {"function": function,
                             **(_LOAD_ERROR or _failure("unavailable"))})
        _bump(function, "fallback_missing")
        return python_call()
    try:
        native_result = native_call(native)
    except Exception as exc:                            # noqa: BLE001
        record = _failure("native_error", exc)
        if selected == "strict_rust":
            _bump(function, "refused")
            raise
        _record(_FALLBACKS, {"function": function, **record})
        _bump(function, "fallback_error")
        return python_call()
    if selected == "shadow":
        _bump(function, "shadow")
        python_result = python_call()
        if python_result != native_result:
            _record(_MISMATCHES, {
                "function": function,
                "python": _summary(python_result),
                "native": _summary(native_result),
            })
            _bump(function, "mismatch")
        return python_result
    _bump(function, "native")
    return native_result


def receipts() -> dict[str, dict[str, int]]:
    """Execution counters per public wrapper (no document content)."""
    with _COND:
        return {function: dict(counts)
                for function, counts in _RECEIPTS.items()}


def native_execution_count(function: str | None = None) -> int:
    """How many calls returned a native result (verification receipt)."""
    with _COND:
        if function is not None:
            return _RECEIPTS.get(function, {}).get("native", 0)
        return sum(counts.get("native", 0) for counts in _RECEIPTS.values())


def status(*, provenance: bool = False) -> dict:
    """Diagnostics for tests/tools; safe to display and serialize.

    Reads the published state without triggering an import, so a status probe
    never blocks behind (or races) the loader. Every mutable collection is
    copied under the one lock, so a concurrent reload cannot tear the report.
    The raw environment spelling is exported only when it is a legal mode; an
    invalid spelling is reduced to a reason code. ``provenance=True`` hashes
    the loaded extension bytes on demand instead of during every status call.
    The environment is sampled once, and every mutable collection is copied
    under the one lock, so a concurrent reload or dispatch cannot tear the
    report.
    """
    raw = (requested_mode() or "").strip().lower().replace("-", "_")
    if raw in MODES:
        requested, reason, selected = raw, None, raw
    else:
        requested, reason, selected = None, _invalid_mode_code(raw), DEFAULT_MODE
    with _COND:
        state = _LOAD_STATE
        native = _NATIVE
        error = _LOAD_ERROR
        admission = dict(_ADMISSION) if _ADMISSION else None
        native_file = _NATIVE_FILE
        counts = {function: dict(values)
                  for function, values in _RECEIPTS.items()}
        invalid = dict(_INVALID_MODES)
        invalid_total = _INVALID_MODE_TOTAL
        fallbacks = [dict(entry) for entry in _FALLBACKS]
        mismatches = [dict(entry) for entry in _MISMATCHES]
        # T-1553 Wave C: status reports the validated admission snapshot, never
        # a raw attribute read back from the live module.
        native_version = (admission.get("native_version")
                          if admission else None)
        native_unicode = (admission.get("unicode_data_version")
                          if admission else None)
    report = {
        "requested_mode": requested,
        "requested_mode_reason": reason,
        "mode": selected,
        "invalid_modes": invalid,
        "invalid_mode_total": invalid_total,
        "native_module": NATIVE_MODULE,
        "load_state": state,
        "native_available": state == LOADED and native is not None,
        "native_version": native_version,
        "backend_api": BACKEND_API,
        "unicode_data_version": native_unicode,
        "admission": admission,
        "load_error": dict(error) if error else None,
        "fallbacks": fallbacks,
        "mismatches": mismatches,
        "receipts": counts,
    }
    if provenance and state == LOADED:
        report["provenance"] = {
            "native_file": os.path.basename(native_file) if native_file else None,
            "native_file_sha256": _file_digest(native_file),
        }
    return report


def reset_diagnostics() -> None:
    """Clear bounded diagnostics (tests only)."""
    global _INVALID_MODE_TOTAL
    with _COND:
        _FALLBACKS.clear()
        _MISMATCHES.clear()
        _INVALID_MODES.clear()
        _INVALID_MODE_TOTAL = 0
        _RECEIPTS.clear()
