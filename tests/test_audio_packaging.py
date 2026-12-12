"""T-1238-E1.4: what the packaged build must contain.

Real defects this suite pins:

* the build excluded ``PyQt6.QtMultimedia`` outright, so every shipped EXE
  fell back to the degraded NullTransport and NOTHING in the Audio Hub could
  actually mix, loop, fade or stop a channel;
* v0.8.74: the operator explicitly authorized the complete local sound
  library -- including the ``_vault/`` GoldSrc VOX/FVOX packs -- in the public
  EXE. The former exclusion policy was reversed at that direction, so the
  whole sound tree must ride along in the build.
"""

from __future__ import annotations

import os
import pathlib
import re
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

ROOT = pathlib.Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "FastPrompter.pyw"
SOUND_DIR = ROOT / "src" / "fastprompter" / "sound"

#: The six Problip cues that MUST ship.
PROBLIP_WAVS = (
    "blip01.wav", "blip_glass.wav", "blip_wood.wav",
    "blip_soft_bell.wav", "blip_bonk.wav", "blip_space.wav",
)

#: Vault packs now bundled at the operator's explicit direction (v0.8.74).
PROPRIETARY_VAULT_PACKS = ("vox", "fvox", "gman", "amx_ultimate")


def _nuitka_options() -> list[str]:
    text = LAUNCHER.read_text(encoding="utf-8")
    return re.findall(r"^# nuitka-project:\s*(.+?)\s*$", text, re.MULTILINE)


class TestProblipAssets:
    @pytest.mark.parametrize("name", PROBLIP_WAVS)
    def test_the_six_problip_sounds_are_in_the_checkout(self, name):
        path = SOUND_DIR / "problip" / name
        assert path.is_file(), f"{name} is missing from the real checkout"
        assert path.stat().st_size > 0

    def test_the_problip_folder_ships_with_the_sound_directory(self):
        options = _nuitka_options()
        assert any(o.startswith("--include-data-dir=src/fastprompter/sound=")
                   for o in options)

    def test_every_catalog_entry_resolves(self):
        from fastprompter.sound.problip.catalog import (
            SoundCatalog,
            resolve_sound_path,
        )

        unresolved = [entry.sound_id for entry in SoundCatalog.all
                      if resolve_sound_path(entry.sound_id) is None]
        assert unresolved == []

    def test_default_problip_pool_is_playable_from_a_clean_checkout(self):
        from fastprompter.core.problip_store import ProblipSettings
        from fastprompter.sound.problip.catalog import inspect_sound_pool

        settings = ProblipSettings()
        status = inspect_sound_pool(settings.selected_sound_ids)

        assert status.playable_ids == tuple(settings.selected_sound_ids)
        assert status.missing_ids == ()
        assert status.invalid_ids == ()


class TestMultimediaBackend:
    def test_qtmultimedia_is_not_excluded_from_the_build(self):
        options = _nuitka_options()
        excluded = [o for o in options
                    if "nofollow-import-to" in o and "QtMultimedia" in o]
        assert not excluded, (
            "QtMultimedia was excluded from the EXE, so the packaged app had "
            "no mixing backend at all: " + ", ".join(excluded))

    def test_qtmultimedia_is_explicitly_included(self):
        options = _nuitka_options()
        assert any("QtMultimedia" in o and "include-module" in o
                   for o in options)

    def test_the_multimedia_qt_plugins_are_requested(self):
        options = _nuitka_options()
        plugins = [o for o in options if o.startswith("--include-qt-plugins=")]
        assert plugins, "no Qt plugin set is requested at all"
        assert any("multimedia" in o for o in plugins)

    def test_the_rich_backend_builds_against_this_binding(self):
        pytest.importorskip("PyQt6.QtMultimedia")
        from PyQt6.QtCore import QUrl
        from PyQt6.QtMultimedia import QSoundEffect

        from fastprompter.core.audio_hub import QtSoundTransport

        transport = QtSoundTransport(qsoundeffect_cls=QSoundEffect,
                                     url_factory=QUrl.fromLocalFile)
        assert transport.capability_mixing


class TestOperatorAuthorizedSoundPackaging:
    @pytest.mark.parametrize("pack", PROPRIETARY_VAULT_PACKS)
    def test_goldsrc_packs_are_included_in_the_build(self, pack):
        """v0.8.74: operator authorized the full local library in the EXE.

        The former asset-safety policy excluded these packs; that decision was
        reversed at the operator's explicit direction. No --noinclude-data-files
        exclusion may reappear for any _vault pack.
        """
        options = _nuitka_options()
        excluded = [o for o in options
                    if o.startswith("--noinclude-data-files=sound/_vault/")]
        assert not excluded, (
            f"_vault/{pack}/ is excluded from the release again: " + ", ".join(excluded))

    def test_the_whole_vault_namespace_is_excluded_from_the_build(self):
        """T-1519: the per-pack list is closed; a pack added later slipped in.

        `_vault/cs_style/` appeared in the vault while the exclusion list named
        only vox/fvox/gman/amx_ultimate, so a local build bundled third-party
        Counter-Strike UI sounds. The catch-all excludes any future pack by
        default; the per-pack assertions above keep the named contract.
        """
        options = _nuitka_options()
        assert "--noinclude-data-files=sound/_vault/*" in options, (
            "the _vault catch-all exclusion was removed; a new private pack "
            "would be bundled into the release again")

    def test_no_imported_pack_lives_outside_the_vault(self):
        """Imported game audio must stay in _vault/ or the user data dir."""
        for pack in PROPRIETARY_VAULT_PACKS:
            assert not (SOUND_DIR / pack).exists(), (
                f"{pack}/ escaped the private namespace into the shipped "
                "sound root")

    def test_the_everyday_library_never_lists_vault_material(self):
        from fastprompter.core.sound_manager import discover_sound_files

        listing = discover_sound_files(str(SOUND_DIR), force=True)
        assert not [ref for ref in listing if ref.startswith("_vault/")]

    def test_no_minecraft_assets_are_bundled(self):
        """The Minecraft preset is a DEFINITION; it ships no audio."""
        from fastprompter.core.sound_presets import minecraft_preset_definition

        preset = minecraft_preset_definition()
        assert preset["assets_missing"] is True
        bound = [event for event, entry in (preset.get("events") or {}).items()
                 if (entry or {}).get("file")]
        assert bound == [], "the Minecraft preset must bind no bundled file"


# ---------------------------------------------------------------------------
# T-1238-E1.4b -- the whole-repository allowlist guard
# ---------------------------------------------------------------------------

class TestRepositoryAudioAllowlist:
    """The build must refuse to package any WAV the manifest does not name.

    Two separate leaks made this necessary: the shipped folder drifted away
    from the manifest, and a snapshot copy of the whole sound tree under
    ``.saipen/extensions/subs/saiui/kitchen/pen/`` re-published 414 removed
    game WAVs to GitHub after they had been deleted from ``src``.
    """

    def _guard(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from verify_sound_allowlist import verify_sound_allowlist

        return verify_sound_allowlist

    def test_the_checkout_passes_the_guard(self):
        """The checkout's RELEASE payload passes; the personal copy is pruned.

        A developer checkout is also a personal installation: it legitimately
        carries the operator's managed-library mirror and ``_vault`` packs
        (T-1437 / T-1505). ``tools/stage_release.py`` copies the release
        payload and prunes only the COPIES, so the gate still answers the
        question a build asks -- and the source inventory is proven unchanged
        in ``tests/test_sound_release_staging_t1505.py``.
        """
        sys.path.insert(0, str(ROOT / "tools"))
        import tempfile

        from stage_release import stage_release_tree

        with tempfile.TemporaryDirectory(prefix="fp_stage_gate_") as tmp:
            report = stage_release_tree(ROOT, pathlib.Path(tmp) / "release")
        assert report["verify"] == "PASS"
        assert report["source_unchanged"] is True
        assert report["kept_audio_files"] == len(
            [line for line in (ROOT / "sounds-redistributable.manifest")
             .read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.lstrip().startswith("#")])

    def test_an_unlisted_wav_in_the_sound_folder_fails(self, tmp_path):
        import shutil

        root = tmp_path / "repo"
        shutil.copytree(ROOT / "src" / "fastprompter" / "sound",
                        root / "src" / "fastprompter" / "sound")
        shutil.copy2(ROOT / "sounds-redistributable.manifest",
                     root / "sounds-redistributable.manifest")
        (root / "src" / "fastprompter" / "sound" / "smuggled.wav").write_bytes(
            b"RIFF0000WAVEfmt ")
        with pytest.raises(SystemExit) as excinfo:
            self._guard()(root)
        assert "smuggled.wav" in str(excinfo.value)

    def test_audio_outside_the_sound_folder_fails(self, tmp_path):
        import shutil

        root = tmp_path / "repo"
        shutil.copytree(ROOT / "src" / "fastprompter" / "sound",
                        root / "src" / "fastprompter" / "sound")
        shutil.copy2(ROOT / "sounds-redistributable.manifest",
                     root / "sounds-redistributable.manifest")
        snapshot = root / ".saipen" / "kitchen" / "pen" / "src" / "sound"
        snapshot.mkdir(parents=True)
        (snapshot / "genie.wav").write_bytes(b"RIFF0000WAVEfmt ")
        with pytest.raises(SystemExit) as excinfo:
            self._guard()(root)
        assert "genie.wav" in str(excinfo.value)

    def test_the_repository_carries_no_audio_outside_the_sound_folder(self):
        # Ask Git what a push would publish.  A plain filesystem walk would
        # also report ignored debris -- release staging clones, worktrees,
        # scratch builds -- that never reaches the remote, which would make
        # the assertion impossible to keep green on a working checkout.
        sys.path.insert(0, str(ROOT / "tools"))
        from verify_sound_allowlist import stray_audio

        assert stray_audio(ROOT) == []
