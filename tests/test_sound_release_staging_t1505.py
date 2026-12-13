"""T-1505 / SRC-184, tightened by T-1539: release input is an allowlist.

Three independent facts are pinned here, against a REAL staging run of this
checkout through ``tools/stage_release.py``:

SOUND01 the staged release sound folder is exactly the manifest set;
SOUND02 no ``_vault`` asset reaches the release;
SOUND03 no unlisted WAV/MP3/other audio reaches the release;
SOUND07 a missing manifested file fails the guard;
SOUND08 an extra unlisted file fails the guard;
SOUND10 the private source assets stay byte-identical through staging.

T-1539 adds the positive-payload half: a private database, a container archive
or an unknown sidecar is not copied even temporarily, the staged tree is
re-verified against the allowlist, the whole release input is fingerprinted
(not just audio), links/junctions and destination aliases are refused, and
``verify_sound_allowlist`` itself fails on a non-audio payload under ``sound/``
and on a published archive carrying audio.

The developer checkout is EXPECTED to carry the operator's private audio (the
mirror of their addon library, plus ``_vault`` packs). That is not a release
defect: ``core.sound_library`` resolves personal audio from the user-data
roots (``<data>/sound_library`` and ``<data>/addon/sounds``), and the release
rule applies to the ARTIFACT. Staging therefore copies the allowlisted inputs
and never touches the source.

SOUND04/05/06 (every picker offers the packaged fallbacks; the managed and
addon roots stay selectable) live with the picker composition in
``tests/test_t1510_selectable_sound_inventory.py`` and
``tests/test_addon_sounds_t1457.py``. SOUND09 (the built EXE's payload is
rejected when it carries unexpected audio) lives in
``tests/test_release_artifact_gate.py``.
"""

from __future__ import annotations

import os
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "src", ROOT / "tools"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import stage_release  # noqa: E402
from stage_release import (  # noqa: E402
    SOUNDS_REL,
    input_inventory,
    inventory_digest,
    stage_release_tree,
)
from verify_sound_allowlist import (  # noqa: E402
    MANIFEST_REL,
    read_manifest,
    shipped_wavs,
    verify_sound_allowlist,
)


@pytest.fixture(scope="module")
def staged(tmp_path_factory):
    """One real staging run of this checkout, plus the source inventory."""
    before = input_inventory(ROOT)
    dest = tmp_path_factory.mktemp("release_stage") / "tree"
    report = stage_release_tree(ROOT, dest)
    after = input_inventory(ROOT)
    return {
        "dest": dest,
        "report": report,
        "before": before,
        "after": after,
        "manifest": {name.casefold() for name in read_manifest(ROOT)},
    }


def _staged_audio(dest: Path) -> list[Path]:
    return sorted(
        path for path in dest.rglob("*")
        if path.is_file() and path.suffix.lower() in {".wav", ".mp3", ".ogg", ".flac"}
    )


def _minimal_root(tmp_path: Path, *, name="root") -> Path:
    root = tmp_path / name
    sound = root / SOUNDS_REL
    sound.mkdir(parents=True)
    for rel in stage_release.RELEASE_FILES:
        (root / rel).write_text("x", encoding="utf-8")
    (root / "sounds-redistributable.manifest").write_text("a.wav\n",
                                                          encoding="utf-8")
    (sound / "a.wav").write_bytes(b"RIFFaaaaWAVE")
    (sound / "problip").mkdir()
    (sound / "problip" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "main.py").write_text("print('x')\n", encoding="utf-8")
    (root / "src" / "fastprompter" / "presets").mkdir(parents=True)
    (root / "src" / "fastprompter" / "presets" / "01.md").write_text(
        "# preset\n", encoding="utf-8")
    (root / "_res").mkdir()
    (root / "_res" / "logo.png").write_bytes(b"png")
    (root / "tools").mkdir()
    for tool in stage_release.RELEASE_TOOLS:
        shutil.copy2(ROOT / "tools" / tool, root / "tools" / tool)
    return root


def test_the_staged_sound_folder_is_exactly_the_manifest(staged):
    """SOUND01: what a release ships is what the manifest licenses."""
    sound = staged["dest"] / SOUNDS_REL
    staged_wavs = {
        path.relative_to(sound).as_posix().casefold()
        for path in sound.rglob("*")
        if path.is_file()
        and path.suffix.lower() in {".wav", ".mp3", ".ogg", ".flac"}
    }
    assert staged_wavs == staged["manifest"]
    assert verify_sound_allowlist(staged["dest"]) == 0


def test_no_vault_assets_reach_the_release(staged):
    """SOUND02 (policy updated by f0fbcf1): only MANIFESTED vault assets ship.

    The operator authorized redistribution of the full local library
    including _vault packs, so staged _vault files must all be manifest
    entries -- an unlisted vault file is still a leak.
    """
    sound = staged["dest"] / SOUNDS_REL
    allowed = staged["manifest"]
    leaked = [
        path for path in _staged_audio(staged["dest"])
        if "_vault" in path.relative_to(staged["dest"]).parts
        and path.relative_to(sound).as_posix().casefold() not in allowed
    ]
    assert leaked == []


def test_no_unlisted_audio_reaches_the_release(staged):
    """SOUND03: no stray audio, nothing outside the vetted folder.

    Manifested MP3/OGG entries ship (f0fbcf1); the contract is the
    manifest, not the suffix.
    """
    sound = staged["dest"] / SOUNDS_REL
    allowed = staged["manifest"]
    for path in _staged_audio(staged["dest"]):
        rel = path.relative_to(sound).as_posix().casefold()
        assert rel in allowed, f"unlisted audio reached the release: {rel}"


def test_no_private_payload_reaches_the_staging_tree(staged):
    """T-1539: the positive allowlist, verified on the staged tree itself."""
    dest = staged["dest"]
    forbidden = [
        path for path in dest.rglob("*")
        if path.is_file() and (
            path.suffix.lower() in stage_release.ARCHIVE_SUFFIXES
            or path.suffix.lower() in stage_release.DB_SUFFIXES
            or path.name == "info.txt")
    ]
    assert forbidden == []
    assert staged["report"]["payload_allowlist_verified"] is True
    assert staged["report"]["staged_by_category"]["sound"] == len(
        staged["manifest"])


def test_the_private_source_assets_are_byte_identical_after_staging(staged):
    """SOUND10: staging copies; it never rewrites the user's library."""
    before, after = staged["before"], staged["after"]
    assert inventory_digest(before) == inventory_digest(after)
    assert before == after
    report = staged["report"]
    assert report["source_unchanged"] is True
    assert report["source_inventory_sha256"] == report["source_inventory_after_sha256"]
    assert report["source_inventory_sha256"] == inventory_digest(before)


def test_the_report_counts_are_truthful(staged):
    report = staged["report"]
    assert report["verify"] == "PASS"
    assert report["kept_audio_files"] == len(staged["manifest"])
    assert report["source_audio_files"] == sum(
        1 for rel in staged["before"]
        if rel.startswith(SOUNDS_REL.as_posix() + "/")
        and Path(rel).suffix.lower() in stage_release.AUDIO_SUFFIXES)
    assert report["source_input_files"] == len(staged["before"])
    assert sum(report["staged_by_category"].values()) == report["staged_files"]
    assert sum(report["excluded_by_reason"].values()) == report["excluded_files"]


def _release_minimal(root: Path) -> None:
    """A tiny valid release tree: manifest and its files."""
    sound = root / SOUNDS_REL
    sound.mkdir(parents=True)
    shutil.copy2(ROOT / "sounds-redistributable.manifest",
                 root / "sounds-redistributable.manifest")
    for name in read_manifest(ROOT):
        target = sound / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / SOUNDS_REL / name, target)


def test_a_missing_manifested_file_fails_the_guard(tmp_path):
    """SOUND07: a dropped fallback cannot pass as a complete package."""
    root = tmp_path / "release"
    _release_minimal(root)
    victim = next((root / SOUNDS_REL).rglob("*.wav"))
    victim.unlink()
    with pytest.raises(SystemExit) as excinfo:
        verify_sound_allowlist(root)
    assert "MANIFESTED BUT ABSENT" in str(excinfo.value)
    assert victim.name.casefold() in str(excinfo.value).casefold()


def test_an_extra_unlisted_file_fails_the_guard(tmp_path):
    """SOUND08: an unlisted original cannot ride along silently."""
    root = tmp_path / "release"
    _release_minimal(root)
    (root / SOUNDS_REL / "smuggled.wav").write_bytes(b"RIFF0000WAVEfmt ")
    with pytest.raises(SystemExit) as excinfo:
        verify_sound_allowlist(root)
    assert "UNLISTED" in str(excinfo.value)
    assert "smuggled.wav" in str(excinfo.value)


def test_a_private_database_under_sound_fails_the_guard(tmp_path):
    """T-1539 red: the old guard only looked at audio suffixes."""
    root = tmp_path / "release"
    _release_minimal(root)
    (root / SOUNDS_REL / "operator.db").write_bytes(b"private")
    with pytest.raises(SystemExit) as excinfo:
        verify_sound_allowlist(root)
    assert "UNEXPECTED FILE IN SOUND FOLDER" in str(excinfo.value)
    assert "operator.db" in str(excinfo.value)


def test_a_container_with_audio_under_sound_fails_the_guard(tmp_path):
    """T-1539 red: a ZIP was invisible to the WAV-only guard."""
    root = tmp_path / "release"
    _release_minimal(root)
    with zipfile.ZipFile(root / SOUNDS_REL / "pack.zip", "w") as bundle:
        bundle.writestr("personal.wav", b"RIFF0000WAVEfmt ")
    with pytest.raises(SystemExit) as excinfo:
        verify_sound_allowlist(root)
    assert "pack.zip" in str(excinfo.value)


def test_a_published_archive_with_audio_is_detected(tmp_path):
    """T-1539 red: archive_audio_leaks existed but was never called."""
    root = tmp_path / "release"
    _release_minimal(root)
    docs = root / "docs"
    docs.mkdir()
    with zipfile.ZipFile(docs / "snapshot.zip", "w") as bundle:
        bundle.writestr("deep/capture.wav", b"RIFF0000WAVEfmt ")
    with pytest.raises(SystemExit) as excinfo:
        verify_sound_allowlist(root)
    assert "snapshot.zip" in str(excinfo.value)
    assert "ARCHIVE CARRIES AUDIO" in str(excinfo.value)


def test_staging_excludes_private_payload_from_the_copy(tmp_path):
    root = _minimal_root(tmp_path)
    sound = root / SOUNDS_REL
    (sound / "operator.db").write_bytes(b"private")
    (sound / "info.txt").write_text("doc", encoding="utf-8")
    (sound / "evil.mp3").write_bytes(b"audio")
    with zipfile.ZipFile(sound / "pack.zip", "w") as bundle:
        bundle.writestr("personal.wav", b"RIFF0000WAVEfmt ")
    (root / "_res" / "secret.zip").write_bytes(b"PK")

    report = stage_release_tree(root, tmp_path / "stage")

    assert report["payload_allowlist_verified"] is True
    assert report["excluded_by_reason"]["unlisted-audio"] == 1
    assert report["excluded_by_reason"]["unexpected-sound-payload"] == 2
    assert report["excluded_by_reason"]["unexpected-sound-container"] == 1
    assert report["excluded_by_reason"]["archive-container"] == 1
    staged_files = {
        path.relative_to(tmp_path / "stage").as_posix()
        for path in (tmp_path / "stage").rglob("*") if path.is_file()
    }
    assert "src/fastprompter/sound/operator.db" not in staged_files
    assert "src/fastprompter/sound/info.txt" not in staged_files
    assert "src/fastprompter/sound/evil.mp3" not in staged_files
    assert "src/fastprompter/sound/pack.zip" not in staged_files
    assert "_res/secret.zip" not in staged_files


def test_staging_refuses_a_missing_manifest(tmp_path):
    root = _minimal_root(tmp_path)
    (root / "sounds-redistributable.manifest").unlink()
    with pytest.raises(SystemExit, match="sound allowlist missing"):
        stage_release_tree(root, tmp_path / "stage")


def test_staging_refuses_a_manifested_but_absent_sound(tmp_path):
    root = _minimal_root(tmp_path)
    (root / SOUNDS_REL / "a.wav").unlink()
    with pytest.raises(SystemExit, match="missing from the source tree"):
        stage_release_tree(root, tmp_path / "stage")


def test_staging_refuses_windows_equivalent_source_names(tmp_path):
    root = _minimal_root(tmp_path)
    (root / "src" / "ss.py").write_text("", encoding="utf-8")
    (root / "src" / "\u00df.py").write_text("", encoding="utf-8")
    with pytest.raises(SystemExit, match="Windows-equivalent path aliases"):
        stage_release_tree(root, tmp_path / "stage")


def test_staging_refuses_a_destination_inside_the_source(tmp_path):
    root = _minimal_root(tmp_path)
    with pytest.raises(SystemExit, match="OUTSIDE the source tree"):
        stage_release_tree(root, root / "stage")


def test_staging_refuses_a_destination_containing_the_source(tmp_path):
    root = _minimal_root(tmp_path / "inner")
    with pytest.raises(SystemExit, match="must not contain the source"):
        stage_release_tree(root, tmp_path)


def test_staging_refuses_a_linked_source_file(tmp_path):
    root = _minimal_root(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("secret", encoding="utf-8")
    link = root / "src" / "linked.py"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("this Windows session cannot create a symlink")
    with pytest.raises(SystemExit, match="link or reparse point"):
        stage_release_tree(root, tmp_path / "stage")


def test_staging_refuses_a_source_rewrite_during_the_copy(tmp_path, monkeypatch):
    root = _minimal_root(tmp_path)
    real_copy = shutil.copy2

    def racing_copy(source, target, *args, **kwargs):
        result = real_copy(source, target, *args, **kwargs)
        if Path(source).name == "FastPrompter.pyw":
            Path(source).write_text("changed while staging", encoding="utf-8")
        return result

    monkeypatch.setattr(stage_release.shutil, "copy2", racing_copy)
    with pytest.raises(SystemExit) as excinfo:
        stage_release_tree(root, tmp_path / "stage")
    assert "source release input changed" in str(excinfo.value)


def test_vault_tree_does_not_break_the_allowlist_gate(tmp_path):
    """Cycle-3: the operator's private _vault library inside the sound
    tree must not make verify_sound_allowlist permanently red on the
    operator machine (CI never sees the vault). Vault files are still
    refused by staging (SOUND02 above) -- only the gate's shipped-set
    definition changes."""
    root = tmp_path / "tree"
    (root / SOUNDS_REL / "_vault" / "fvox").mkdir(parents=True)
    (root / SOUNDS_REL / "_vault" / "fvox" / "alert.wav").write_bytes(b"RIFF")
    (root / SOUNDS_REL / "info.txt").write_text("addon folder", encoding="utf-8")
    for name in ("Click.wav",):
        (root / SOUNDS_REL / name).write_bytes(b"RIFF")
    (root / MANIFEST_REL).write_text(
        (ROOT / MANIFEST_REL).read_text(encoding="utf-8"), encoding="utf-8")
    # Seed the manifested files so only the vault delta is under test.
    for rel in (ROOT / MANIFEST_REL).read_text(encoding="utf-8").splitlines():
        rel = rel.strip()
        if rel and not rel.startswith("#"):
            target = root / SOUNDS_REL / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.is_file():
                target.write_bytes(b"RIFF")
    shipped = shipped_wavs(root, read_manifest(root))
    manifested_vault = ROOT / MANIFEST_REL
    manifest_text = manifested_vault.read_text(encoding="utf-8")
    if "_vault/" in manifest_text:
        # Integration shape: manifest names the vault packs; they ARE
        # shipped-eligible and must be present for the gate to pass.
        assert any(s.startswith("_vault/") for s in shipped), shipped[:3]
    else:
        # Main shape: vault is the private addon library; unmanifested
        # vault files must not count as shipped.
        assert "vault" not in " ".join(shipped_wavs(root, set())), shipped[:3]
    assert verify_sound_allowlist(root) == 0
