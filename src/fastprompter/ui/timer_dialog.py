"""Timer manager — create, edit and test limit-reset countdowns.

Opened by clicking the clock in the top bar. The common case ("remind me in
4 days 11 hours") stays one row: name, when, Add. Description, repeat,
sound, volume and colour sit underneath for when they're wanted, and a
Test button fires a throwaway copy in 5s so nobody has to wait four days to
find out their alarm was silent.
"""

from __future__ import annotations

import datetime

from PyQt6.QtCore import QDate, QDateTime, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCalendarWidget,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTabWidget,
    QTimeEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fastprompter.core import pomodoro, sound_library
from fastprompter.core.duration import PRESETS, format_remaining, resolve_target
from fastprompter.core.interval_preview import IntervalPreviewController
from fastprompter.core.timers import (
    COLOR_STATIC,
    COLOR_TEMPERATURE,
    KIND_ALARM,
    KIND_CALENDAR,
    MAX_TIMER_SOUND_RULES,
    REPEAT_CHOICES,
    REPEAT_DAILY,
    REPEAT_INTERVAL,
    REPEAT_MONTHLY,
    REPEAT_NONE,
    REPEAT_WEEKLY,
    REPEAT_YEARLY,
    SOUND_MODE_POOL,
    SOUND_MODE_SINGLE,
    Timer,
    alarm_display,
    month_markers,
    timers_on_date,
)
from fastprompter.core.translations import tr
from fastprompter.ui.analog_clock import BigAnalogClock

_SOUNDS = ("tick", "click", "new", "save", "delete", "clear", "silo", "snippet")
_TEST_DELAY_S = 5


class _SingleShotTimer:
    """A stoppable single-shot timer shim over QTimer.

    T-1517: the interval preview controller needs a timer it can cancel
    (a wheel scroll that changes again before the debounce window must kill
    the pending preview). ``QTimer.singleShot`` returns no object, so this
    adapter owns one real QTimer so ``stop()`` is effective.
    """

    __slots__ = ("_timer",)

    def __init__(self, delay_ms, fn):
        self._timer = QTimer()
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(fn)
        self._timer.start(max(0, delay_ms))

    def stop(self):
        self._timer.stop()


def _find_sound_index(combo: QComboBox, ref: str) -> int:
    """Find item index in a sound QComboBox, namespace-faithful.

    Named events and file refs live in separate namespaces and must not
    collide on display-text identity (CORE-003):
      * a bare name ("click") matches only a named-event item,
      * "file:Click.wav" / "file:click.wav" match only file items,
      * a legacy unprefixed "Click.wav" is treated as a file alias.
    Matching is by itemData only, case-insensitively on the stem.
    """
    if not ref:
        return -1
    ref = str(ref)
    ref_is_file = ref.startswith("file:") or ref.lower().endswith(".wav")
    ref_stem = ref[5:] if ref.startswith("file:") else ref
    ref_stem = ref_stem[:-4] if ref_stem.lower().endswith(".wav") else ref_stem
    ref_stem_l = ref_stem.lower()

    # 1. Exact itemData match (already namespace-correct)
    idx = combo.findData(ref)
    if idx >= 0:
        return idx

    # 2. Namespace-faithful stem match on itemData
    for i in range(combo.count()):
        d = combo.itemData(i)
        if not isinstance(d, str):
            continue
        d_is_file = d.startswith("file:") or d.lower().endswith(".wav")
        if d_is_file != ref_is_file:
            continue
        d_stem = d[5:] if d.startswith("file:") else d
        d_stem = d_stem[:-4] if d_stem.lower().endswith(".wav") else d_stem
        if d_stem.lower() == ref_stem_l:
            return i
    return -1


def _set_combo_sound(combo: QComboBox, ref, lang="EN") -> None:
    """Select a stored sound ref, honestly showing a '(missing)' entry when the
    ref is not in the library so the stored value survives save/reload (CORE-005).

    The displayed item keeps the ORIGINAL ref as itemData, so closing the dialog
    without re-picking preserves exactly what was stored, and replacement
    persists the new ref verbatim (T-1251: a stored sound reference keeps its
    EXACT token). When the ref resolves only through the stem-insensitive
    match -- e.g. "file:newday.wav" against a checkout holding "newday.wav" --
    the matched item's userData is REWRITTEN to the original token, so a
    save-back can never silently re-case a stored reference.
    """
    if not ref:
        return
    ref = str(ref)
    idx = _find_sound_index(combo, ref)
    if idx >= 0:
        if str(combo.itemData(idx)) != ref:
            combo.setItemData(idx, ref)
        combo.setCurrentIndex(idx)
        return
    # unresolved: carry the real ref in itemData, label it as missing
    marker = f"<{ref}> (missing)"
    for i in range(combo.count() - 1, -1, -1):
        if str(combo.itemData(i)) == ref or combo.itemText(i).endswith("(missing)"):
            combo.removeItem(i)
    combo.addItem(marker, ref)
    combo.setCurrentIndex(combo.count() - 1)


# The canonical 24h Chime preset lives in core (T-1359): default_profile
# bakes the SAME list into a fresh profile, so a second literal here would
# be a copy that can drift from what new users actually get.
from fastprompter.core.interval_preset_store import (  # noqa: E402
    KIND_COLLECTION,
    KIND_SINGLE,
    IntervalPresetStore,
    PresetNotFoundError,
    PresetValidationError,
)
from fastprompter.core.interval_presets import (  # noqa: E402
    DAYPART_CHIME_RULES,
)

DEFAULT_INTERVAL_RULES = DAYPART_CHIME_RULES


# ---------------------------------------------------------------------------
# T-1005 / T-1006. One reusable block of "how this timer behaves" controls.
#
# Alarm and Calendar forms differ in time/repeat/name fields, but the behaviour
# knobs (show notification, show in top bar, heat/static colour, default volume,
# single vs random-pool sound) are identical truth. This widget owns them once
# so the two forms never duplicate 150 lines of sound/notify/topbar form.
# ---------------------------------------------------------------------------

class _TimerBehaviorEditor(QWidget):
    """Reusable timer-behaviour editor: notify / top-bar / colour / sound."""

    # (sound_ref, volume) the host should audition immediately — volume 0.0-1.0.
    # CORE-005: EXPLICIT gestures only (Test button, quick-sound click, a
    # deliberate combo activation). Those must never be debounced.
    previewRequested = pyqtSignal(str, float)

    # (sound_ref, volume) the selection moved — a wheel tick, arrow-key
    # navigation, or the currentIndexChanged half of a mouse pick. The host
    # COALESCES these through one dialog-wide audition policy so a single
    # gesture can never request two overlapping previews.
    soundSelected = pyqtSignal(str, float)

    def __init__(self, main_win, lang, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self.lang = lang
        self._sound_choices = []  # [(display, ref), ...] built once per dialog

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        # ---- notify / top-bar toggles ----
        toggles = QHBoxLayout()
        toggles.setSpacing(4)
        self.cb_show_notif = QCheckBox(tr("Show notification", lang))
        self.cb_show_notif.setChecked(True)
        self.cb_show_topbar = QCheckBox(tr("Show in top bar", lang))
        self.cb_show_topbar.setChecked(True)
        toggles.addWidget(self.cb_show_notif)
        toggles.addWidget(self.cb_show_topbar)
        toggles.addStretch(1)
        lay.addLayout(toggles)

        # ---- colour + default volume ----
        basics = QHBoxLayout()
        basics.setSpacing(4)
        self.cb_temp = QCheckBox(tr("Heat colour", lang))
        self.cb_temp.setChecked(True)
        self.cb_temp.setToolTip(tr(
            "Colour warms from blue to red as the deadline nears.\n"
            "Off: always the same colour.", lang))
        basics.addWidget(self.cb_temp)

        self.spin_vol = QDoubleSpinBox()
        self.spin_vol.setRange(0.0, 1.0)
        self.spin_vol.setDecimals(2)
        self.spin_vol.setSingleStep(0.05)
        self.spin_vol.setValue(0.5)
        self.spin_vol.setToolTip(tr("Alarm volume (0.00-1.00)", lang))
        basics.addWidget(QLabel(tr("Vol", lang)))
        basics.addWidget(self.spin_vol)
        basics.addStretch(1)
        lay.addLayout(basics)

        # ---- single sound vs random pool ----
        self.cb_pool = QCheckBox(tr("Random sound pool", lang))
        self.cb_pool.setToolTip(tr(
            "Play a random sound from a pool of rules, each with its own\n"
            "time window and volume. Off: the single sound above is used.", lang))
        lay.addWidget(self.cb_pool)

        sound_row = QHBoxLayout()
        sound_row.setSpacing(4)
        self.cb_sound = QComboBox()
        self.cb_sound.setMaxVisibleItems(20)
        self.cb_sound.setToolTip(tr(
            "Alarm sound — the named events first, then every file in the "
            "library", lang))
        self._fill_sound_choices()
        sound_row.addWidget(self.cb_sound, 1)

        self.btn_preview_sound = QPushButton(tr("Test", lang))
        self.btn_preview_sound.setToolTip(tr("Preview currently selected sound", lang))
        # A lambda, not a bare slot: clicked emits ``checked`` and a bare
        # connection would land that False in the ``explicit`` parameter.
        self.btn_preview_sound.clicked.connect(
            lambda _checked=False: self._preview_single(explicit=True))
        sound_row.addWidget(self.btn_preview_sound)
        lay.addLayout(sound_row)

        # Quick Sound bar (10 buttons, 2x5 grid)
        self.quick_bar = QWidget()
        qb_lay = QGridLayout(self.quick_bar)
        qb_lay.setContentsMargins(0, 0, 0, 0)
        qb_lay.setSpacing(2)
        lay.addWidget(self.quick_bar)
        self._quick_buttons = []
        self._rebuild_quick_bar()

        # ---- pool editor ----
        self.pool = QTableWidget()
        self.pool.setColumnCount(5)
        self.pool.setHorizontalHeaderLabels([
            tr("On", lang), tr("Sound", lang),
            tr("From", lang), tr("To", lang), tr("Volume", lang),
        ])
        self.pool.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.pool.horizontalHeader().setStretchLastSection(True)
        self.pool.setVisible(False)
        lay.addWidget(self.pool)

        pool_btns = QHBoxLayout()
        pool_btns.setSpacing(4)
        self.btn_pool_add = QPushButton(tr("Add sound", lang))
        self.btn_pool_add.clicked.connect(self._pool_add)
        self.btn_pool_remove = QPushButton(tr("Remove sound", lang))
        self.btn_pool_remove.clicked.connect(self._pool_remove)
        pool_btns.addWidget(self.btn_pool_add)
        pool_btns.addWidget(self.btn_pool_remove)
        pool_btns.addStretch(1)
        lay.addLayout(pool_btns)
        self.btn_pool_add.setVisible(False)
        self.btn_pool_remove.setVisible(False)

        self.cb_pool.toggled.connect(self._on_pool_toggled)
        self._suppress_preview = False
        # CORE-005: ONE gesture, ONE audition. A mouse pick emits
        # currentIndexChanged AND activated, and the old wiring sent both
        # straight to the sound manager -- two overlapping previews for one
        # click, and a chorus while wheel-scrolling. The selection signal is
        # the coalesced route (debounced, replace-latest) and the activation
        # signal is the immediate route; the dialog runs both through a single
        # IntervalPreviewController, whose immediate() preempts the queued one.
        # The Test button below stays immediate on purpose.
        self.cb_sound.currentIndexChanged.connect(self._on_sound_index_changed)
        self.cb_sound.activated.connect(lambda _i: self._preview_single(explicit=True))
        lay.addStretch(1)

    def _on_sound_index_changed(self, index):
        if getattr(self, "_suppress_preview", False):
            return
        self._preview_single()

    def _emit_pool_preview(self, sound, vol):
        """Route one pool-row audition through the coalescing route."""
        if not self.cb_pool.isChecked():
            return
        v = vol.value()
        ref = sound.currentData() or "tick"
        self.soundSelected.emit(ref, self.spin_vol.value() if v < 0 else v)

    def _quick_bar_slots(self):
        saved = getattr(self.main_win, "data", {}).get("sound_quick_bar") if hasattr(self.main_win, "data") else None
        return _normalize_quick_bar_slots(saved)

    def _save_quick_bar_slots(self, slots):
        if hasattr(self.main_win, "data") and isinstance(self.main_win.data, dict):
            self.main_win.data["sound_quick_bar"] = list(slots)
            self.main_win.mark_dirty()

    def _rebuild_quick_bar(self):
        lay = self.quick_bar.layout()
        while self._quick_buttons:
            self._quick_buttons.pop().deleteLater()
        for idx, ref in enumerate(self._quick_bar_slots()):
            label = ref[5:] if ref.startswith("file:") else ref
            if label.lower().endswith(".wav"):
                label = label[:-4]
            btn = QPushButton(label or "-")
            btn.setFixedHeight(20)
            btn.setToolTip(tr(
                "Click: pick '{}' & preview.\nRight-click: store current sound here.",
                self.lang).format(label))
            btn.clicked.connect(lambda _=False, i=idx: self._quick_pick(i))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda _pos, i=idx: self._quick_store(i))
            lay.addWidget(btn, idx // 5, idx % 5)
            self._quick_buttons.append(btn)

    def _quick_pick(self, idx):
        slots = self._quick_bar_slots()
        if 0 <= idx < len(slots):
            ref = slots[idx]
            self.select_sound(ref)
            # CORE-005: a quick-sound click is an explicit gesture -- one
            # immediate audition, never a debounced one.
            self._preview_single(explicit=True)

    def _quick_store(self, idx):
        ref = self.cb_sound.currentData()
        if not ref:
            return
        slots = self._quick_bar_slots()
        if 0 <= idx < len(slots):
            slots[idx] = ref
            self._save_quick_bar_slots(slots)
            self._rebuild_quick_bar()

    # -- cached sound choices ------------------------------------------------
    def _fill_sound_choices(self):
        """Build the sound combo from the dialog's shared inventory (PERF-002).

        The inventory is built once per dialog and shared by every sound combo,
        so the library is scanned a single time no matter how many selections
        exist (alarm, calendar, temp, pool rows, interval, pomo work/break).
        """
        dlg = self.parent()
        if hasattr(dlg, "_sound_inventory"):
            inventory = dlg._sound_inventory()
        else:
            inventory = [(name, name) for name in _SOUNDS]
            try:
                files = self.main_win.sound_manager.get_available_sounds() or []
            except Exception:
                files = []
            favs = set(self.main_win.data.get("sound_favorites", [])) if self.main_win else set()
            for rel in files:
                text = f"★ {rel}" if rel in favs else rel
                inventory.append((text, f"file:{rel}"))
        self.cb_sound.setMaxVisibleItems(20)
        self.cb_sound.clear()
        self._sound_choices = list(inventory)
        for disp, ref in self._sound_choices:
            self.cb_sound.addItem(disp, ref)

    def select_sound(self, value):
        self._suppress_preview = True
        try:
            _set_combo_sound(self.cb_sound, value)
        finally:
            self._suppress_preview = False

    # -- pool table ----------------------------------------------------------
    def _on_pool_toggled(self, on):
        self.cb_sound.setVisible(not on)
        self.pool.setVisible(on)
        self.btn_pool_add.setVisible(on)
        self.btn_pool_remove.setVisible(on)
        self._refresh_pool_buttons()

    def _refresh_pool_buttons(self):
        at_cap = self.pool.rowCount() >= MAX_TIMER_SOUND_RULES
        self.btn_pool_add.setEnabled(not at_cap)

    def _default_rule(self):
        ref = self.cb_sound.currentData() or "tick"
        return {"sound": ref, "enabled": True, "all_day": True,
                "start_minute": 0, "end_minute": 0, "volume": None}

    def _pool_add(self):
        if self.pool.rowCount() >= MAX_TIMER_SOUND_RULES:
            return
        self._pool_append_row(self._default_rule())
        self._refresh_pool_buttons()
        self._preview_pool_row(self.pool.rowCount() - 1)

    def _pool_remove(self):
        row = self.pool.currentRow()
        if row < 0:
            return
        self.pool.removeRow(row)
        self._refresh_pool_buttons()

    def _pool_append_row(self, rule):
        r = self.pool.rowCount()
        self.pool.insertRow(r)
        self._pool_set_row(r, rule)

    def _pool_set_row(self, r, rule):
        en = QCheckBox()
        en.setChecked(bool(rule.get("enabled", True)))
        self.pool.setCellWidget(r, 0, en)

        sound = QComboBox()
        sound.setMaxVisibleItems(20)
        for disp, ref in self._sound_choices:
            sound.addItem(disp, ref)
        _set_combo_sound(sound, rule.get("sound") or "tick")
        self.pool.setCellWidget(r, 1, sound)

        frm = QTimeEdit()
        frm.setDisplayFormat("HH:mm")
        frm.setToolTip(tr("00:00 to 00:00 means All Day", self.lang))
        # Support legacy "all_day" flag if it exists, translating to 00:00-00:00
        is_all_day = bool(rule.get("all_day", True))
        st = 0 if is_all_day else rule.get("start_minute", 0)
        en_m = 0 if is_all_day else rule.get("end_minute", 0)
        frm.setTime(_minute_to_time(st))
        self.pool.setCellWidget(r, 2, frm)

        to = QTimeEdit()
        to.setDisplayFormat("HH:mm")
        to.setToolTip(tr("00:00 to 00:00 means All Day", self.lang))
        to.setTime(_minute_to_time(en_m))
        self.pool.setCellWidget(r, 3, to)

        vol = QDoubleSpinBox()
        vol.setRange(-1.0, 1.0)
        vol.setDecimals(2)
        vol.setSingleStep(0.05)
        vol.setSpecialValueText(tr("Timer", self.lang))
        v = rule.get("volume", None)
        # legacy int 0-10 -> 0.0-1.0
        if v is not None:
            try:
                if isinstance(v, bool):
                    v = None
                else:
                    fv = float(v)
                    if fv > 1.0 and fv <= 10.0 and float(fv).is_integer():
                        fv = fv / 10.0
                    v = max(0.0, min(1.0, fv))
            except (TypeError, ValueError):
                v = None
        vol.setValue(-1.0 if v is None else float(v))
        self.pool.setCellWidget(r, 4, vol)

        sound.currentIndexChanged.connect(
            lambda _i, s=sound, v=vol: self._on_pool_sound_changed(s, v))
        sound.activated.connect(
            lambda _i, s=sound, v=vol: self._preview_pool_widgets(s, v))

    def _on_pool_sound_changed(self, sound, vol):
        if getattr(self, "_suppress_preview", False):
            return
        # CORE-005: a pool row's selection change coalesces, exactly like the
        # single-sound combo. The row's own `activated` connection above still
        # delivers the immediate audition for a deliberate pick.
        self._emit_pool_preview(sound, vol)

    def _read_pool_rules(self):
        out = []
        for r in range(self.pool.rowCount()):
            en = self.pool.cellWidget(r, 0)
            sound = self.pool.cellWidget(r, 1)
            frm = self.pool.cellWidget(r, 2)
            to = self.pool.cellWidget(r, 3)
            vol = self.pool.cellWidget(r, 4)
            ref = sound.currentData() or "tick"
            start = _time_to_minute(frm.time())
            end = _time_to_minute(to.time())
            # If 0 to 0, it means all_day = True in the config
            all_day = (start == 0 and end == 0)
            v = vol.value()
            out.append({
                "sound": ref,
                "enabled": en.isChecked(),
                "all_day": all_day,
                "start_minute": start if not all_day else 0,
                "end_minute": end if not all_day else 0,
                "volume": None if v < 0 else v,
            })
        return out

    # -- preview (user activation only) -------------------------------------
    def _preview_single(self, explicit=False):
        """One audition request for the single-sound combo.

        ``explicit`` marks the routes that must play NOW: the Test button and a
        deliberate activation (Enter / a mouse pick). Those still go through
        ``previewRequested``. A bare index change — arrow keys, a wheel tick,
        or the first half of a mouse pick — goes through ``soundSelected`` so
        the dialog can coalesce it. CORE-005.
        """
        if self.cb_pool.isChecked():
            return
        ref = self.cb_sound.currentData() or "tick"
        volume = self.spin_vol.value()
        if explicit:
            self.previewRequested.emit(ref, volume)
        else:
            self.soundSelected.emit(ref, volume)

    def _preview_pool_row(self, row):
        if not self.cb_pool.isChecked():
            return
        if row < 0 or row >= self.pool.rowCount():
            return
        sound = self.pool.cellWidget(row, 1)
        vol = self.pool.cellWidget(row, 4)
        # Explicit route: this is the "play THIS row now" entry point. The
        # combo's own currentIndexChanged is the coalesced one.
        self._preview_pool_widgets(sound, vol)

    def _preview_pool_widgets(self, sound, vol):
        """Preview one pool row straight from its widgets.

        Emits the EFFECTIVE volume: a rule whose volume says "inherit the
        timer default" resolves to THIS editor's volume spin, so the host
        never has to guess which editor a preview request came from.
        """
        if not self.cb_pool.isChecked():
            return
        v = vol.value()
        ref = sound.currentData() or "tick"
        self.previewRequested.emit(ref, self.spin_vol.value() if v < 0 else v)

    # -- validation --------------------------------------------------------
    def validate(self):
        """First pool-row problem as a user message, or None.

        One rule, enforced by every form that can save a timer: a
        non-all-day row whose start equals end matches nothing, ever, so it
        must not be saved as an apparently active rule.
        """
        for i in range(self.pool.rowCount()):
            frm = self.pool.cellWidget(i, 2)
            to = self.pool.cellWidget(i, 3)
            start = _time_to_minute(frm.time())
            end = _time_to_minute(to.time())
            if start == end and start != 0:
                return tr("Sound rule {} has an empty time range.", self.lang) \
                    .format(i + 1)
        return None

    def select_bad_row(self):
        """Highlight the first offending pool row, if any."""
        for i in range(self.pool.rowCount()):
            frm = self.pool.cellWidget(i, 2)
            to = self.pool.cellWidget(i, 3)
            start = _time_to_minute(frm.time())
            end = _time_to_minute(to.time())
            if start == end and start != 0:
                self.pool.setCurrentCell(i, 0)
                return True
        return False

    # -- public API used by the forms ---------------------------------------
    def load_timer(self, timer):
        self._suppress_preview = True
        try:
            self.cb_show_notif.setChecked(timer.show_notification)
            self.cb_show_topbar.setChecked(timer.show_in_top_bar)
            self.cb_temp.setChecked(timer.color_mode == COLOR_TEMPERATURE)
            self.spin_vol.setValue(timer.volume)
            self.select_sound(timer.sound)
            is_pool = timer.sound_mode == SOUND_MODE_POOL
            self.cb_pool.setChecked(is_pool)
            self.pool.setRowCount(0)
            for rule in timer.sound_rules:
                self._pool_append_row(rule)
            self._refresh_pool_buttons()
        finally:
            self._suppress_preview = False

    def reset_defaults(self):
        self._suppress_preview = True
        try:
            self.cb_show_notif.setChecked(True)
            self.cb_show_topbar.setChecked(True)
            self.cb_temp.setChecked(True)
            self.spin_vol.setValue(0.5)
            self.select_sound("tick")
            self.cb_pool.setChecked(False)
            self.pool.setRowCount(0)
            self._refresh_pool_buttons()
        finally:
            self._suppress_preview = False
        self._refresh_pool_buttons()

    def timer_kwargs(self):
        """Validated behaviour kwargs for Timer(...) / Timer mutation."""
        if self.cb_pool.isChecked():
            return {
                "show_notification": self.cb_show_notif.isChecked(),
                "show_in_top_bar": self.cb_show_topbar.isChecked(),
                "color_mode": COLOR_TEMPERATURE if self.cb_temp.isChecked()
                else COLOR_STATIC,
                "volume": self.spin_vol.value(),
                "sound_mode": SOUND_MODE_POOL,
                "sound_rules": self._read_pool_rules(),
                "sound": self.cb_sound.currentData() or "tick",
            }
        return {
            "show_notification": self.cb_show_notif.isChecked(),
            "show_in_top_bar": self.cb_show_topbar.isChecked(),
            "color_mode": COLOR_TEMPERATURE if self.cb_temp.isChecked()
            else COLOR_STATIC,
            "volume": self.spin_vol.value(),
            "sound_mode": SOUND_MODE_SINGLE,
            "sound_rules": [],
            "sound": self.cb_sound.currentData() or "tick",
        }


def _minute_to_time(minute):
    from PyQt6.QtCore import QTime
    minute = max(0, min(1439, int(minute)))
    return QTime(minute // 60, minute % 60)


def _time_to_minute(t):
    return t.hour() * 60 + t.minute()


_QUICK_BAR_SLOT_COUNT = 10
_QUICK_BAR_DEFAULT_SLOTS = [
    "file:newday.wav", "file:tick_on.wav", "file:tick_off.wav",
    "file:menu1.wav", "file:chime_bell_ding1.wav", "file:panel_open.wav",
    "file:pop.wav", "file:click_soft.wav", "file:timer_tick_pack.wav",
    "file:blip_b.wav",
]


def _normalize_quick_bar_slots(saved):
    if isinstance(saved, list) and len(saved) == _QUICK_BAR_SLOT_COUNT:
        return list(saved)
    return list(_QUICK_BAR_DEFAULT_SLOTS)


class TimerDialog(QDialog):
    def __init__(self, main_win, initial_tab: int | str = 0):
        super().__init__(main_win if isinstance(main_win, QWidget) else None)
        self.main_win = main_win
        if hasattr(main_win, "_clear_missed_alert"):
            main_win._clear_missed_alert()
        self.lang = getattr(main_win, "_current_lang", "EN")
        self._editing_id = None
        self._editing_object_id = None
        self._editing_original_target = None
        self._editing_original_anchor = None
        # Interval reminder editor state. Identity is the stable logical rule
        # id; ``_interval_loaded_state`` is the snapshot used for dirty checks.
        self._interval_cur = None
        self._interval_cur_object_id = None
        self._interval_loaded_state = None
        self._interval_loading_form = False
        self._interval_reloading = False
        self._interval_reordering = False
        self._interval_reset_backup = None
        # T-1517: single authoritative interval sound audition policy. Owns
        # the debounce/coalesce/replace-latest semantics so the combo never
        # double-previews from currentIndexChanged + activated (or from wheel).
        self._interval_preview = IntervalPreviewController(
            self.main_win.sound_manager,
            timer_factory=_SingleShotTimer)
        self.setWindowTitle(tr("Timers", self.lang))
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(780, 520)
        self.setMinimumSize(560, 360)
        try:
            self.setStyleSheet(main_win.styleSheet())
        except Exception:
            pass

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(4)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        outer.addWidget(self.tabs)

        alarms_page = QWidget()
        alarms_page._timer_refresh = self._refresh_alarms
        root = QVBoxLayout(alarms_page)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(4)
        self.tabs.addTab(alarms_page, tr("Alarms", self.lang))
        self._build_interval_tab()

        # ---- existing timers tree ----
        self.list = QTreeWidget()
        self._alarm_rows = []
        self.list.setHeaderLabels([tr("Name", self.lang), tr("Time", self.lang), tr("Remaining", self.lang)])
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setRootIsDecorated(False)
        self.list.setMinimumHeight(100)
        self.list.setMaximumHeight(135)
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.list.setColumnWidth(1, 110)
        self.list.setColumnWidth(2, 95)
        self.list.setToolTip(tr(
            "Click a timer to edit it.\nColour shows how close it is.",
            self.lang))
        self.list.itemClicked.connect(lambda *_: self.edit_selected())
        self.list.currentItemChanged.connect(self._on_timer_current_changed)
        root.addWidget(self.list, 0)

        # ---- row actions directly under list ----
        actions = QHBoxLayout()
        actions.setSpacing(4)
        self.btn_edit = QPushButton(tr("Edit", self.lang))
        self.btn_edit.clicked.connect(self.edit_selected)
        actions.addWidget(self.btn_edit)

        self.btn_toggle = QPushButton(tr("Disable", self.lang))
        self.btn_toggle.setToolTip(tr("Disable or enable the selected timer", self.lang))
        self.btn_toggle.clicked.connect(self.toggle_selected)
        actions.addWidget(self.btn_toggle)

        self.btn_snooze = QPushButton(tr("+10m", self.lang))
        self.btn_snooze.setToolTip(tr("Push the selected timer back 10 minutes", self.lang))
        self.btn_snooze.clicked.connect(self.snooze_selected)
        actions.addWidget(self.btn_snooze)

        self.btn_subtract = QPushButton(tr("-10m", self.lang))
        self.btn_subtract.setToolTip(tr("Pull the selected timer forward 10 minutes", self.lang))
        self.btn_subtract.clicked.connect(self.subtract_selected)
        actions.addWidget(self.btn_subtract)

        self.btn_remove = QPushButton(tr("Delete", self.lang))
        self.btn_remove.setToolTip(tr("Delete the selected timer", self.lang))
        self.btn_remove.clicked.connect(self.remove_selected)
        actions.addWidget(self.btn_remove)

        actions.addStretch(1)
        self.btn_cancel_edit = QPushButton(tr("New", self.lang))
        self.btn_cancel_edit.setToolTip(tr("Clear the form", self.lang))
        self.btn_cancel_edit.clicked.connect(self.clear_form)
        actions.addWidget(self.btn_cancel_edit)
        root.addLayout(actions)

        # ---- Grouped Form Panels ----
        form_split = QHBoxLayout()
        form_split.setSpacing(6)

        # Left Group: Timing & Details
        group_timing = QGroupBox(tr("Alarm Details & Timing", self.lang).replace("&", "&&"))
        timing_lay = QVBoxLayout(group_timing)
        timing_lay.setContentsMargins(6, 6, 6, 6)
        timing_lay.setSpacing(4)

        # Name & Description
        name_desc_lay = QHBoxLayout()
        name_desc_lay.setSpacing(4)
        self.in_name = QLineEdit()
        self.in_name.setPlaceholderText(tr("Name (e.g. Claude limit)", self.lang))
        self.in_name.setToolTip(tr("What is resetting", self.lang))
        name_desc_lay.addWidget(self.in_name, 2)

        self.in_desc = QLineEdit()
        self.in_desc.setPlaceholderText(tr("Description (optional)", self.lang))
        self.in_desc.setToolTip(tr("Shown in notification popup", self.lang))
        self.in_desc.returnPressed.connect(self.commit)
        name_desc_lay.addWidget(self.in_desc, 2)
        timing_lay.addLayout(name_desc_lay)

        # Quick Delays Bar
        quick_row = QHBoxLayout()
        quick_row.setSpacing(3)
        self.btn_quick_10m = QPushButton(tr("in 10m", self.lang))
        self.btn_quick_10m.clicked.connect(lambda: self._quick_pick("10m"))
        quick_row.addWidget(self.btn_quick_10m)

        self.btn_quick_1h = QPushButton(tr("in 1h", self.lang))
        self.btn_quick_1h.clicked.connect(lambda: self._quick_pick("1h"))
        quick_row.addWidget(self.btn_quick_1h)

        self.btn_quick_tonight = QPushButton(tr("tonight", self.lang))
        self.btn_quick_tonight.clicked.connect(lambda: self._quick_pick("tonight"))
        quick_row.addWidget(self.btn_quick_tonight)

        self.btn_quick_tomorrow = QPushButton(tr("tomorrow", self.lang))
        self.btn_quick_tomorrow.clicked.connect(lambda: self._quick_pick("tomorrow"))
        quick_row.addWidget(self.btn_quick_tomorrow)
        timing_lay.addLayout(quick_row)

        # Time Input + Preset Combo + Repeat
        when_row = QHBoxLayout()
        when_row.setSpacing(4)
        self.in_when = QLineEdit()
        self.in_when.setPlaceholderText(tr("4 days 11 hours / 18:30", self.lang))
        self.in_when.setToolTip(tr(
            "A delay: 4 days 11 hours, 4d 11h, 90m, 1h30, 1.5h\n"
            "or a clock time: 18:30, tomorrow 9:00\n"
            "Russian works too. Press Enter to add.", self.lang))
        self.in_when.returnPressed.connect(self.commit)
        when_row.addWidget(self.in_when, 3)

        self.cb_preset = QComboBox()
        self.cb_preset.setToolTip(tr("Ready-made delays", self.lang))
        self.cb_preset.addItem(tr("Preset", self.lang), "")
        for label, value in PRESETS:
            self.cb_preset.addItem(label, value)
        self.cb_preset.currentIndexChanged.connect(self._preset_picked)
        when_row.addWidget(self.cb_preset, 2)

        self.cb_repeat = QComboBox()
        self.cb_repeat.setToolTip(tr("How often it repeats", self.lang))
        for r in REPEAT_CHOICES:
            if r == REPEAT_INTERVAL:
                continue  # Custom intervals have their own dedicated tab.
            self.cb_repeat.addItem(tr(r.capitalize(), self.lang), r)
        when_row.addWidget(self.cb_repeat, 2)
        timing_lay.addLayout(when_row)

        # Picker Row
        picker_row = QHBoxLayout()
        picker_row.setSpacing(4)
        self.date_time_picker = QDateTimeEdit()
        self.date_time_picker.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.date_time_picker.setCalendarPopup(True)
        self.date_time_picker.setTimeSpec(Qt.TimeSpec.LocalTime)
        self.date_time_picker.setDateTime(QDateTime.currentDateTime().addSecs(3600))
        self._style_calendar_popup()
        picker_row.addWidget(self.date_time_picker, 3)

        self.btn_pick_now = QPushButton(tr("Now", self.lang))
        self.btn_pick_now.clicked.connect(lambda: self.date_time_picker.setDateTime(QDateTime.currentDateTime()))
        picker_row.addWidget(self.btn_pick_now, 1)

        self.btn_use_picker = QPushButton(tr("Use Picker", self.lang))
        self.btn_use_picker.clicked.connect(self._use_picker_value)
        picker_row.addWidget(self.btn_use_picker, 1)
        timing_lay.addLayout(picker_row)

        timing_lay.addStretch(1)

        form_split.addWidget(group_timing, 1)

        # Right Group: Sound & Notification
        group_sound = QGroupBox(tr("Notification & Sound", self.lang).replace("&", "&&"))
        sound_lay = QVBoxLayout(group_sound)
        sound_lay.setContentsMargins(6, 6, 6, 6)
        sound_lay.setSpacing(3)

        self._behavior = _TimerBehaviorEditor(self.main_win, self.lang, self)
        self._behavior.previewRequested.connect(self._preview_sound)
        self._behavior.soundSelected.connect(self._preview_selected)
        sound_lay.addWidget(self._behavior)

        form_split.addWidget(group_sound, 1)
        root.addLayout(form_split)

        # Legacy aliases for tests/callers
        self.cb_sound = self._behavior.cb_sound
        self.spin_vol = self._behavior.spin_vol
        self.cb_temp = self._behavior.cb_temp
        self.btn_test = getattr(self._behavior, "btn_preview_sound", None)

        # Feedback label
        self.lbl_hint = QLabel("")
        self.lbl_hint.setWordWrap(True)
        root.addWidget(self.lbl_hint)
        self.in_when.textChanged.connect(self._preview)

        # Bottom master actions
        bottom_bar = QHBoxLayout()
        bottom_bar.setSpacing(6)
        self.btn_commit = QPushButton(tr("Add", self.lang))
        self.btn_commit.clicked.connect(self.commit)
        bottom_bar.addWidget(self.btn_commit)

        bottom_bar.addStretch(1)
        btn_close = QPushButton(tr("Close", self.lang))
        btn_close.clicked.connect(self.accept)
        bottom_bar.addWidget(btn_close)
        root.addLayout(bottom_bar)

        self._build_temp_tab()
        self._build_productivity_tab()
        self._build_calendar_tab()

        # Size to the Calendar tab's natural height so it fits without a
        # scrollbar by default; smaller screens still scroll via the
        # QScrollArea fallback inside _build_calendar_tab.
        cal_page = self.cal.parent()
        if cal_page is not None:
            bar = self.tabs.tabBar()
            bar_h = bar.height() if bar is not None else 30
            want = cal_page.sizeHint().height() + bar_h + 20
            screen = QApplication.primaryScreen()
            max_h = int(screen.availableGeometry().height() * 0.85) if screen else 820
            self.resize(780, min(max(520, want), max_h))

        self.tabs.currentChanged.connect(self._on_tab_changed)
        target_tab = 0
        if isinstance(initial_tab, int):
            if 0 <= initial_tab < self.tabs.count():
                target_tab = initial_tab
        elif isinstance(initial_tab, str):
            for idx in range(self.tabs.count()):
                if initial_tab.lower() in self.tabs.tabText(idx).lower():
                    target_tab = idx
                    break
        self.tabs.setCurrentIndex(target_tab)
        self._on_tab_changed(target_tab)

        # keep the countdown column honest while the dialog is open
        self._tick = QTimer(self)
        self._tick.timeout.connect(self.refresh)
        self._tick.start(1000)

        self.refresh()

    _TAB_SIZES = {
        0: (740, 460),  # Alarms
        1: (1160, 400),  # Interval Notifications
        2: (640, 480),  # Temp Timer
        3: (740, 480),  # Productivity
        4: (740, 430),  # Calendar
    }
    _TAB_MIN_SIZES = {
        0: (640, 390),
        1: (1160, 360),
        2: (500, 220),
        3: (560, 380),
        4: (640, 390),
    }

    def _on_tab_changed(self, idx):
        """Dynamically fit dialog dimensions to the active tab's content.

        PERF-003: switching tabs triggers a full catch-up refresh so the now-
        visible tab shows current state immediately instead of waiting for the
        next 1 Hz tick (which will only refresh the newly active tab).
        """
        # Leaving the reminder editor with unsaved edits must not be silent.
        last_tab = getattr(self, "_interval_last_tab", None)
        if (last_tab is not None
                and last_tab == getattr(self, "_interval_tab_index", None)
                and idx != last_tab
                and getattr(self, "interval_in_name", None) is not None
                and self._interval_is_dirty()):
            if not self._interval_confirm_leave_current():
                self.tabs.blockSignals(True)
                try:
                    self.tabs.setCurrentIndex(last_tab)
                finally:
                    self.tabs.blockSignals(False)
                return
        self._interval_last_tab = idx
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            if widget is not None:
                if i == idx:
                    widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
                else:
                    widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        min_w, min_h = self._TAB_MIN_SIZES.get(idx, (480, 220))
        target_w, target_h = self._TAB_SIZES.get(idx, (680, 380))
        self.setMinimumSize(min_w, min_h)
        self.resize(target_w, target_h)
        self.adjustSize()
        self.resize(max(target_w, min_w), max(target_h, min_h))
        self._refresh_all()

    def _on_timer_current_changed(self, current, _previous=None):
        """Keep row actions in sync with the list view and load it into the editor form."""
        self._update_buttons()
        if current is not None:
            try:
                self.list.scrollToItem(
                    current, QAbstractItemView.ScrollHint.EnsureVisible)
            except Exception:
                pass
            self.edit_selected()

    def _build_temp_tab(self):
        """Temporary countdown timer that doesn't need to be saved as an alarm."""
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)

        intro = QLabel(tr(
            "Shift+Click the clock for a quick timer. Each press adds time to the same countdown; "
            "normal alarms stay untouched.", self.lang))
        intro.setWordWrap(True)
        lay.addWidget(intro)

        mid_lay = QHBoxLayout()
        mid_lay.setSpacing(6)

        # Left Group: Controls & Actions
        left_group = QGroupBox(tr("Alarm Details & Timing", self.lang).replace("&", "&&"))
        left_lay = QVBoxLayout(left_group)
        left_lay.setContentsMargins(6, 6, 6, 6)
        left_lay.setSpacing(4)

        cfg_factory = getattr(self.main_win, "temp_timer_template", None)
        cfg = cfg_factory() if callable(cfg_factory) else {
            "name": "Temp Timer", "increment_minutes": 15,
            "description": "",
            "delete_after_fire": False, "sound": "tick", "volume": 5,
            "color_mode": COLOR_TEMPERATURE,
            "show_notification": True, "show_in_top_bar": True,
            "sound_mode": SOUND_MODE_SINGLE, "sound_rules": [],
        }

        # Name & Description
        self.in_temp_name = QLineEdit(cfg["name"])
        self.in_temp_name.setPlaceholderText(tr("Name (e.g. Temp Timer)", self.lang))
        self.in_temp_name.setToolTip(tr("Name shown beside the countdown", self.lang))
        self.in_temp_name.editingFinished.connect(self._temp_settings_changed)
        left_lay.addWidget(self.in_temp_name)

        self.in_temp_desc = QLineEdit(cfg.get("description", ""))
        self.in_temp_desc.setPlaceholderText(tr("Optional notification text", self.lang))
        self.in_temp_desc.setToolTip(tr(
            "Shown in the notification popup when Temp Timer fires", self.lang))
        self.in_temp_desc.editingFinished.connect(self._temp_settings_changed)
        left_lay.addWidget(self.in_temp_desc)

        # Quick Add Buttons
        quick_lbl = QLabel(tr("Add now", self.lang))
        left_lay.addWidget(quick_lbl)
        quick = QHBoxLayout()
        quick.setSpacing(3)
        for minutes, label in ((15, "+15m"), (30, "+30m"),
                               (45, "+45m"), (60, "+1h"), (75, "+1h15m")):
            button = QPushButton(label)
            button.setToolTip(tr("Add {} minutes to Temp Timer", self.lang).format(minutes))
            button.clicked.connect(lambda _checked=False, m=minutes: self._add_temp(m))
            quick.addWidget(button)
        left_lay.addLayout(quick)

        # Default increment & Delete after fire
        inc_row = QHBoxLayout()
        inc_row.setSpacing(4)
        inc_row.addWidget(QLabel(tr("Default add:", self.lang)))
        self.spin_temp_increment = QSpinBox()
        self.spin_temp_increment.setRange(1, 24 * 60)
        self.spin_temp_increment.setSuffix(tr(" min", self.lang))
        self.spin_temp_increment.setValue(cfg["increment_minutes"])
        self.spin_temp_increment.valueChanged.connect(self._temp_settings_changed)
        inc_row.addWidget(self.spin_temp_increment)
        inc_row.addStretch(1)
        left_lay.addLayout(inc_row)

        self.cb_temp_delete = QCheckBox(tr("Delete after fire", self.lang))
        self.cb_temp_delete.setChecked(cfg["delete_after_fire"])
        self.cb_temp_delete.setToolTip(tr(
            "Remove this temporary timer after its sound and notification. "
            "Off keeps it visible as done until you remove it.", self.lang))
        self.cb_temp_delete.toggled.connect(self._temp_settings_changed)
        left_lay.addWidget(self.cb_temp_delete)

        self.lbl_temp_status = QLabel("")
        self.lbl_temp_status.setWordWrap(True)
        left_lay.addWidget(self.lbl_temp_status)

        left_lay.addStretch(1)

        actions = QHBoxLayout()
        actions.setSpacing(4)
        self.btn_temp_test = QPushButton(tr("Test", self.lang))
        self.btn_temp_test.setToolTip(tr(
            "Test these settings in 5 seconds; nothing is saved as a timer.",
            self.lang))
        self.btn_temp_test.clicked.connect(self._test_temp)
        actions.addWidget(self.btn_temp_test)
        self.btn_temp_add = QPushButton(tr("Start / Add", self.lang))
        self.btn_temp_add.clicked.connect(lambda: self._add_temp())
        actions.addWidget(self.btn_temp_add)
        self.btn_temp_remove = QPushButton(tr("Remove Temp Timer", self.lang))
        self.btn_temp_remove.clicked.connect(self._remove_temp)
        actions.addWidget(self.btn_temp_remove)
        left_lay.addLayout(actions)

        mid_lay.addWidget(left_group, 1)

        # Right Group: Behavior & Sound
        right_group = QGroupBox(tr("Notification & Sound", self.lang).replace("&", "&&"))
        right_lay = QVBoxLayout(right_group)
        right_lay.setContentsMargins(6, 6, 6, 6)
        right_lay.setSpacing(3)

        self._temp_behavior = _TimerBehaviorEditor(self.main_win, self.lang, self)
        self._temp_behavior.previewRequested.connect(self._preview_sound)
        self._temp_behavior.soundSelected.connect(self._preview_selected)
        temp_factory = getattr(self.main_win, "_temp_timer", None)
        existing = temp_factory() if callable(temp_factory) else None
        if existing is not None:
            self.in_temp_name.setText(existing.name)
            self.in_temp_desc.setText(existing.description)
            self.cb_temp_delete.blockSignals(True)
            self.cb_temp_delete.setChecked(existing.delete_after_fire)
            self.cb_temp_delete.blockSignals(False)
            self._temp_behavior.load_timer(existing)
        else:
            from fastprompter.core.timers import Timer
            self._temp_behavior.load_timer(Timer(
                cfg["name"], datetime.datetime.now(),
                sound=cfg["sound"], volume=cfg["volume"],
                color_mode=cfg["color_mode"],
                show_notification=cfg["show_notification"],
                show_in_top_bar=cfg["show_in_top_bar"],
                sound_mode=cfg["sound_mode"], sound_rules=cfg["sound_rules"],
            ))
        right_lay.addWidget(self._temp_behavior)
        mid_lay.addWidget(right_group, 1)

        lay.addLayout(mid_lay)

        page._timer_refresh = self._refresh_temp_tab
        self.tabs.addTab(page, tr("Temp Timer", self.lang))
        self._refresh_temp_tab()

    def _temp_settings(self):
        values = self._temp_behavior.timer_kwargs()
        values.update({
            "name": self.in_temp_name.text().strip() or tr("Temp Timer", self.lang),
            "description": self.in_temp_desc.text().strip(),
            "increment_minutes": self.spin_temp_increment.value(),
            "delete_after_fire": self.cb_temp_delete.isChecked(),
        })
        return values

    def _temp_settings_changed(self, _value=None):
        if (hasattr(self, "_temp_behavior")
                and hasattr(self.main_win, "configure_temp_timer")):
            self.main_win.configure_temp_timer(self._temp_settings())

    def _add_temp(self, minutes=None):
        settings = self._temp_settings()
        if hasattr(self.main_win, "add_temp_timer"):
            self.main_win.add_temp_timer(minutes, settings)
        self._refresh_temp_tab()

    def _test_temp(self):
        """Test the current Temp Timer behaviour without creating a timer."""
        if not hasattr(self.main_win, "test_timer_notification"):
            return
        err = self._temp_behavior.validate()
        if err is not None:
            self.lbl_temp_status.setText(err)
            self._temp_behavior.select_bad_row()
            return
        values = self._temp_settings()
        probe = Timer(
            name=values["name"],
            description=values["description"],
            target=datetime.datetime.now(),
            repeat=REPEAT_NONE,
            temporary=True,
            delete_after_fire=values["delete_after_fire"],
            **{key: values[key] for key in (
                "sound", "volume", "color_mode", "show_notification",
                "show_in_top_bar", "sound_mode", "sound_rules")},
        )
        self.main_win.test_timer_notification(probe, _TEST_DELAY_S)
        self.lbl_temp_status.setText(
            tr("Test fires in {} seconds", self.lang).format(_TEST_DELAY_S))

    def _remove_temp(self):
        if hasattr(self.main_win, "remove_temp_timer"):
            self.main_win.remove_temp_timer()
        self._refresh_temp_tab()

    def _refresh_temp_tab(self):
        if not hasattr(self, "lbl_temp_status"):
            return
        temp_factory = getattr(self.main_win, "_temp_timer", None)
        temp = temp_factory() if callable(temp_factory) else None
        if temp is None:
            self.lbl_temp_status.setText(tr("No Temp Timer running.", self.lang))
            self.btn_temp_remove.setEnabled(False)
            return
        state = tr("done", self.lang) if temp.fired else format_remaining(temp.remaining())
        self.lbl_temp_status.setText(
            tr("{} — {}", self.lang).format(temp.name, state))
        self.btn_temp_remove.setEnabled(True)

    # ------------------------------------------------------------------
    def _build_productivity_tab(self):
        """Work/break timer, the my_timer2 model as a first-class feature."""
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(3)

        self.lbl_pomo_clock = QLabel("")
        self.lbl_pomo_clock.setAlignment(Qt.AlignmentFlag.AlignCenter)
        from fastprompter.ui.ui_scale import scale_qss as _scale_qss
        self.lbl_pomo_clock.setStyleSheet(_scale_qss(
            "font-size: 26px; font-weight: bold;"))
        lay.addWidget(self.lbl_pomo_clock)

        self.lbl_pomo_state = QLabel("")
        self.lbl_pomo_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.lbl_pomo_state)

        grid = QGridLayout()
        grid.setSpacing(4)
        grid.addWidget(QLabel(tr("Work", self.lang)), 0, 0)
        self.spin_work_min = QSpinBox()
        self.spin_work_min.setRange(0, 600)
        self.spin_work_min.setSuffix(tr(" min", self.lang))
        grid.addWidget(self.spin_work_min, 0, 1)
        self.spin_work_sec = QSpinBox()
        self.spin_work_sec.setRange(0, 59)
        self.spin_work_sec.setSuffix(tr(" sec", self.lang))
        grid.addWidget(self.spin_work_sec, 0, 2)

        grid.addWidget(QLabel(tr("Break", self.lang)), 1, 0)
        self.spin_break_min = QSpinBox()
        self.spin_break_min.setRange(0, 600)
        self.spin_break_min.setSuffix(tr(" min", self.lang))
        grid.addWidget(self.spin_break_min, 1, 1)
        self.spin_break_sec = QSpinBox()
        self.spin_break_sec.setRange(0, 59)
        self.spin_break_sec.setSuffix(tr(" sec", self.lang))
        grid.addWidget(self.spin_break_sec, 1, 2)
        lay.addLayout(grid)

        for spin in (self.spin_work_min, self.spin_work_sec,
                     self.spin_break_min, self.spin_break_sec):
            spin.valueChanged.connect(lambda _v: self._pomo_durations_changed())

        opts = QHBoxLayout()
        opts.setSpacing(4)
        self.cb_pomo_breaks = QCheckBox(tr("Take breaks", self.lang))
        self.cb_pomo_breaks.setToolTip(tr(
            "Off: the timer stops when the work phase ends\n"
            "instead of starting a break.", self.lang))
        self.cb_pomo_breaks.toggled.connect(self._pomo_options_changed)
        opts.addWidget(self.cb_pomo_breaks)

        self.cb_pomo_repeat = QCheckBox(tr("Keep ringing", self.lang))
        self.cb_pomo_repeat.setToolTip(tr(
            "The alarm keeps sounding until you acknowledge it,\n"
            "so it still catches you if you left the desk.", self.lang))
        self.cb_pomo_repeat.toggled.connect(self._pomo_options_changed)
        opts.addWidget(self.cb_pomo_repeat)
        opts.addStretch(1)
        lay.addLayout(opts)

        # Sound configuration
        sound_group = QGroupBox(tr("Phase Completion Sounds", self.lang))
        s_lay = QGridLayout(sound_group)
        s_lay.setContentsMargins(6, 6, 6, 6)
        s_lay.setSpacing(4)

        self.cb_pomo_sound_en = QCheckBox(tr("Play sound on phase complete", self.lang))
        self.cb_pomo_sound_en.toggled.connect(self._pomo_sound_settings_changed)
        s_lay.addWidget(self.cb_pomo_sound_en, 0, 0, 1, 3)

        s_lay.addWidget(QLabel(tr("Work Sound:", self.lang)), 1, 0)
        self.cb_pomo_work_sound = QComboBox()
        self.cb_pomo_work_sound.setMaxVisibleItems(20)
        self._fill_pomo_sound_choices(self.cb_pomo_work_sound)
        self.cb_pomo_work_sound.currentIndexChanged.connect(self._on_pomo_work_sound_changed)
        s_lay.addWidget(self.cb_pomo_work_sound, 1, 1)

        btn_test_work = QPushButton(tr("Test", self.lang))
        btn_test_work.setFixedWidth(50)
        btn_test_work.clicked.connect(lambda: self._test_pomo_notification("work"))
        s_lay.addWidget(btn_test_work, 1, 2)

        s_lay.addWidget(QLabel(tr("Break Sound:", self.lang)), 2, 0)
        self.cb_pomo_break_sound = QComboBox()
        self.cb_pomo_break_sound.setMaxVisibleItems(20)
        self._fill_pomo_sound_choices(self.cb_pomo_break_sound)
        self.cb_pomo_break_sound.currentIndexChanged.connect(self._on_pomo_break_sound_changed)
        s_lay.addWidget(self.cb_pomo_break_sound, 2, 1)

        btn_test_break = QPushButton(tr("Test", self.lang))
        btn_test_break.setFixedWidth(50)
        btn_test_break.clicked.connect(lambda: self._test_pomo_notification("break"))
        s_lay.addWidget(btn_test_break, 2, 2)

        vol_row = QHBoxLayout()
        vol_row.addWidget(QLabel(tr("Volume:", self.lang)))
        self.spin_pomo_vol = QDoubleSpinBox()
        self.spin_pomo_vol.setRange(0.0, 1.0)
        self.spin_pomo_vol.setSingleStep(0.01)
        self.spin_pomo_vol.setDecimals(2)
        self.spin_pomo_vol.setValue(0.05)
        self.spin_pomo_vol.valueChanged.connect(self._pomo_sound_settings_changed)
        vol_row.addWidget(self.spin_pomo_vol)
        vol_row.addStretch(1)
        s_lay.addLayout(vol_row, 3, 0, 1, 3)

        lay.addWidget(sound_group)

        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.btn_pomo_action = QPushButton(tr("Start", self.lang))
        self.btn_pomo_action.clicked.connect(self._pomo_toggle)
        buttons.addWidget(self.btn_pomo_action)

        self.btn_pomo_silence = QPushButton(tr("Silence", self.lang))
        self.btn_pomo_silence.setToolTip(tr(
            "Stop the repeating alarm without touching the countdown",
            self.lang))
        self.btn_pomo_silence.clicked.connect(self._pomo_acknowledge)
        self.btn_pomo_silence.setVisible(False)
        buttons.addWidget(self.btn_pomo_silence)

        self.btn_pomo_skip = QPushButton(tr("Skip phase", self.lang))
        self.btn_pomo_skip.setToolTip(tr(
            "Jump straight to the other phase", self.lang))
        self.btn_pomo_skip.clicked.connect(self._pomo_skip)
        buttons.addWidget(self.btn_pomo_skip)

        self.btn_pomo_reset = QPushButton(tr("Reset", self.lang))
        self.btn_pomo_reset.clicked.connect(self._pomo_reset)
        buttons.addWidget(self.btn_pomo_reset)
        buttons.addStretch(1)
        lay.addLayout(buttons)
        lay.addStretch(1)

        page._timer_refresh = self._refresh_pomo
        self.tabs.addTab(page, tr("Productivity", self.lang))
        self._load_pomo_into_form()

    def _pomo(self):
        return self.main_win.productivity_timer

    def _sound_inventory(self):
        """One sound-choice inventory per dialog (PERF-002): named events plus
        every library file, favourites-starred. Built once and shared by all six
        sound combos so we never scan the sound library more than once per open.

        The library files are the packaged snapshot, the managed library and
        the addon folder -- the same set Sound Settings offers (T-1510), so an
        imported sound can be picked for the timer too. The ``file:`` prefix
        is the storage form the timer plays back through
        ``SoundManager.play_sound_ref``; the namespace inside it is kept, so
        ``file:user:imported/x.wav`` resolves to the managed root.
        """
        if getattr(self, "_sound_inventory_cache", None) is None:
            items = [(name, name) for name in _SOUNDS]
            try:
                files = self.main_win.sound_manager.get_available_sounds() or []
            except Exception:
                files = []
            favs = (set(self.main_win.data.get("sound_favorites", []))
                    if self.main_win else set())
            for rel in sound_library.list_selectable_sounds(files):
                text = f"★ {rel}" if rel in favs else rel
                items.append((text, f"file:{rel}"))
            self._sound_inventory_cache = items
        return self._sound_inventory_cache

    def _fill_pomo_sound_choices(self, combo):
        combo.clear()
        for disp, ref in self._sound_inventory():
            combo.addItem(disp, ref)

    def _load_pomo_into_form(self):
        """Fill the form from the model without echoing back into it."""
        t = self._pomo()
        self._suppress_pomo_preview = True
        widgets = (self.spin_work_min, self.spin_work_sec,
                   self.spin_break_min, self.spin_break_sec,
                   self.cb_pomo_breaks, self.cb_pomo_repeat,
                   self.cb_pomo_sound_en, self.spin_pomo_vol)
        for w in widgets:
            w.blockSignals(True)
        self.spin_work_min.setValue(t.work_seconds // 60)
        self.spin_work_sec.setValue(t.work_seconds % 60)
        self.spin_break_min.setValue(t.break_seconds // 60)
        self.spin_break_sec.setValue(t.break_seconds % 60)
        self.cb_pomo_breaks.setChecked(t.breaks_enabled)
        self.cb_pomo_repeat.setChecked(t.repeat_alarm)
        self.cb_pomo_sound_en.setChecked(getattr(t, "sound_enabled", True))
        self.spin_pomo_vol.setValue(getattr(t, "volume", 0.05))

        _set_combo_sound(self.cb_pomo_work_sound,
                         getattr(t, "work_sound", "file:timer_tick_pack.wav"))
        _set_combo_sound(self.cb_pomo_break_sound,
                         getattr(t, "break_sound", "file:newday.wav"))

        for w in widgets:
            w.blockSignals(False)
        self._suppress_pomo_preview = False
        self._refresh_pomo()

    def _on_pomo_work_sound_changed(self, _i):
        if getattr(self, "_suppress_pomo_preview", False):
            return
        self._pomo_sound_settings_changed()
        self._test_pomo_notification("work")

    def _on_pomo_break_sound_changed(self, _i):
        if getattr(self, "_suppress_pomo_preview", False):
            return
        self._pomo_sound_settings_changed()
        self._test_pomo_notification("break")

    def _test_pomo_notification(self, phase):
        """Simulate a real phase-completion notification (sound + tray popup)
        using the current form settings, so the user sees how it looks."""
        self._pomo_sound_settings_changed()
        notify = getattr(self.main_win, "_notify_productivity", None)
        if notify is None:
            return
        from fastprompter.core.pomodoro import PHASE_WORK
        notify(PHASE_WORK if phase == "work" else "break")

    def _pomo_sound_settings_changed(self):
        t = self._pomo()
        t.sound_enabled = self.cb_pomo_sound_en.isChecked()
        t.volume = self.spin_pomo_vol.value()
        t.work_sound = self.cb_pomo_work_sound.currentData() or "file:timer_tick_pack.wav"
        t.break_sound = self.cb_pomo_break_sound.currentData() or "file:newday.wav"
        # turning the sound off must silence a still-ringing alarm (CORE-001)
        if not t.sound_enabled and t.alarm_pending:
            t.acknowledge()
            if getattr(self.main_win, "_pomo_alarm_replay_at", None) is not None:
                self.main_win._pomo_alarm_replay_at = None
        self.main_win.save_productivity_timer()
        self._refresh_pomo()

    def _pomo_durations_changed(self):
        self._pomo().apply_durations(
            work_seconds=self.spin_work_min.value() * 60 + self.spin_work_sec.value(),
            break_seconds=self.spin_break_min.value() * 60 + self.spin_break_sec.value(),
        )
        self.main_win.save_productivity_timer()
        self._refresh_pomo()

    def _pomo_options_changed(self, _checked=False):
        t = self._pomo()
        t.breaks_enabled = self.cb_pomo_breaks.isChecked()
        t.repeat_alarm = self.cb_pomo_repeat.isChecked()
        self.main_win.save_productivity_timer()
        self._refresh_pomo()

    def _pomo_toggle(self):
        t = self._pomo()
        # a ringing alarm is silenced by the same button that would start it
        if t.alarm_pending:
            self._pomo_acknowledge()
            return
        t.toggle()
        self.main_win.on_productivity_changed()
        self._refresh_pomo()

    def _pomo_acknowledge(self):
        """Silence a repeating alarm (CORE-001): clear pending + stop replay."""
        t = self._pomo()
        t.acknowledge()
        if getattr(self.main_win, "_pomo_alarm_replay_at", None) is not None:
            self.main_win._pomo_alarm_replay_at = None
        self.main_win.on_productivity_changed()
        self._refresh_pomo()

    def _pomo_skip(self):
        self._pomo().skip_phase()
        self.main_win.on_productivity_changed()
        self._refresh_pomo()

    def _pomo_reset(self):
        self._pomo().reset()
        self.main_win.on_productivity_changed()
        self._refresh_pomo()

    def _refresh_pomo(self):
        t = self._pomo()
        self.lbl_pomo_clock.setText(pomodoro.format_clock(t.remaining))
        self.lbl_pomo_state.setText(t.describe())
        self.btn_pomo_action.setText(
            tr("Pause", self.lang) if t.running
            else tr("Start", self.lang) if t.state == pomodoro.STATE_IDLE
            else tr("Resume", self.lang))
        colour = "#e0a03c" if t.phase == pomodoro.PHASE_BREAK else "#6aa9ff"
        if t.alarm_pending:
            colour = "#e05555"
        from fastprompter.ui.ui_scale import scale_qss as _scale_qss
        self.lbl_pomo_clock.setStyleSheet(_scale_qss(
            f"font-size: 26px; font-weight: bold; color: {colour};"))
        self.btn_pomo_silence.setVisible(bool(t.alarm_pending))

    # ------------------------------------------------------------------
    # T-1006. Calendar tab: events ARE timers (kind="calendar"), stored in
    # the one timers list with the one scheduler. No second dialog, no second
    # persistence, no interval recurrence here.

    _CAL_REPEATS = (REPEAT_NONE, REPEAT_DAILY, REPEAT_WEEKLY,
                    REPEAT_MONTHLY, REPEAT_YEARLY)

    def _build_calendar_tab(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(6, 6, 6, 6)
        v.setSpacing(4)

        mid_lay = QHBoxLayout()
        mid_lay.setSpacing(6)

        # Left Column: Calendar + Events List + Actions
        left_col = QVBoxLayout()
        left_col.setSpacing(3)

        self.cal = QCalendarWidget()
        self.cal.setGridVisible(True)
        self.cal.setSelectionMode(QCalendarWidget.SelectionMode.SingleSelection)
        self.cal.currentPageChanged.connect(self._cal_page_changed)
        self.cal.selectionChanged.connect(self._cal_selection_changed)
        self._style_calendar_widget(self.cal)
        left_col.addWidget(self.cal)

        self.cal_list = QTreeWidget()
        self.cal_list.setHeaderLabels([
            tr("Time", self.lang), tr("Name", self.lang),
            tr("Repeat", self.lang), tr("Sound", self.lang),
            tr("Notify", self.lang), tr("Top bar", self.lang),
            tr("Status", self.lang),
        ])
        self.cal_list.setRootIsDecorated(False)
        self.cal_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.cal_list.itemDoubleClicked.connect(lambda *_: self._cal_edit_selected())
        self.cal_list.currentItemChanged.connect(lambda *_: self._cal_update_buttons())
        self.cal_list.setMaximumHeight(90)
        left_col.addWidget(self.cal_list, 1)

        acts = QHBoxLayout()
        acts.setSpacing(3)
        self.cal_btn_new = QPushButton(tr("New event", self.lang))
        self.cal_btn_new.clicked.connect(self._cal_new)
        self.cal_btn_edit = QPushButton(tr("Edit", self.lang))
        self.cal_btn_edit.clicked.connect(self._cal_edit_selected)
        self.cal_btn_toggle = QPushButton(tr("Enable/Disable", self.lang))
        self.cal_btn_toggle.clicked.connect(self._cal_toggle_selected)
        self.cal_btn_delete = QPushButton(tr("Delete", self.lang))
        self.cal_btn_delete.clicked.connect(self._cal_delete_selected)
        self.cal_btn_today = QPushButton(tr("Today", self.lang))
        self.cal_btn_today.clicked.connect(self._cal_goto_today)
        acts.addWidget(self.cal_btn_new)
        acts.addWidget(self.cal_btn_edit)
        acts.addWidget(self.cal_btn_toggle)
        acts.addWidget(self.cal_btn_delete)
        acts.addWidget(self.cal_btn_today)
        acts.addStretch(1)
        left_col.addLayout(acts)

        mid_lay.addLayout(left_col, 1)

        # Right Column: Event Editor & Behavior
        right_col = QVBoxLayout()
        right_col.setSpacing(3)

        group_event = QGroupBox(tr("Alarm Details & Timing", self.lang).replace("&", "&&"))
        group_event_lay = QVBoxLayout(group_event)
        group_event_lay.setContentsMargins(6, 6, 6, 6)
        group_event_lay.setSpacing(3)

        self.cal_name = QLineEdit()
        self.cal_name.setPlaceholderText(tr("Event name", self.lang))
        group_event_lay.addWidget(self.cal_name)
        self.cal_desc = QLineEdit()
        self.cal_desc.setPlaceholderText(tr("Description (optional)", self.lang))
        group_event_lay.addWidget(self.cal_desc)

        when_row = QHBoxLayout()
        when_row.setSpacing(4)
        self.cal_time = QTimeEdit()
        self.cal_time.setDisplayFormat("HH:mm")
        self.cal_time.setTime(QDateTime.currentDateTime().time())
        self.cal_repeat = QComboBox()
        for r in self._CAL_REPEATS:
            self.cal_repeat.addItem(tr(r.capitalize(), self.lang), r)
        self.cal_enabled = QCheckBox(tr("Enabled", self.lang))
        self.cal_enabled.setChecked(True)
        when_row.addWidget(QLabel(tr("Time", self.lang)))
        when_row.addWidget(self.cal_time)
        when_row.addWidget(QLabel(tr("Repeat", self.lang)))
        when_row.addWidget(self.cal_repeat)
        when_row.addWidget(self.cal_enabled)
        when_row.addStretch(1)
        group_event_lay.addLayout(when_row)
        right_col.addWidget(group_event)

        group_sound = QGroupBox(tr("Notification & Sound", self.lang).replace("&", "&&"))
        group_sound_lay = QVBoxLayout(group_sound)
        group_sound_lay.setContentsMargins(6, 6, 6, 6)
        group_sound_lay.setSpacing(3)

        self._cal_behavior = _TimerBehaviorEditor(self.main_win, self.lang, self)
        self._cal_behavior.previewRequested.connect(self._preview_sound)
        self._cal_behavior.soundSelected.connect(self._preview_selected)
        group_sound_lay.addWidget(self._cal_behavior)
        right_col.addWidget(group_sound)

        cal_commit_row = QHBoxLayout()
        cal_commit_row.setSpacing(4)
        self.btn_cal_commit = QPushButton(tr("Add event", self.lang))
        self.btn_cal_commit.clicked.connect(self._cal_commit)
        self.btn_cal_cancel = QPushButton(tr("New", self.lang))
        self.btn_cal_cancel.clicked.connect(self._cal_new)
        cal_commit_row.addWidget(self.btn_cal_commit)
        cal_commit_row.addWidget(self.btn_cal_cancel)
        cal_commit_row.addStretch(1)
        right_col.addLayout(cal_commit_row)

        self.cal_hint = QLabel("")
        self.cal_hint.setWordWrap(True)
        right_col.addWidget(self.cal_hint)
        right_col.addStretch(1)

        mid_lay.addLayout(right_col, 1)
        v.addLayout(mid_lay)

        page._timer_refresh = self._cal_refresh_if_changed
        self.tabs.addTab(page, tr("Calendar", self.lang))
        self._cal_rows = []
        self._cal_formatted = {}  # date triple -> displayed QColor
        self._cal_editing_id = None
        self._cal_new()
        self._cal_refresh_markers()
        self._cal_refresh_list()
        self._cal_last_signature = self._cal_signature()

    # -- calendar helpers ---------------------------------------------------
    def _cal_visible_timers(self):
        return [t for t in self.main_win.timers if t.kind == KIND_CALENDAR]

    def _cal_selected_date(self):
        return self.cal.selectedDate().toPyDate()

    def _cal_refresh_markers(self):
        """Update only dates whose marker disappeared or changed colour.
        A day whose events are ALL disabled is marked dimmed, never left
        indistinguishable from the background."""
        from PyQt6.QtCore import QDate
        from PyQt6.QtGui import QColor, QTextCharFormat

        y, m = self.cal.yearShown(), self.cal.monthShown()
        try:
            from fastprompter.theme.themes import THEMES
            theme = THEMES.get(self.main_win.data.get("theme", "Default")) or {}
            raw = theme.get("raw_colors", {}) or {}
        except Exception:
            raw = {}
        accent = QColor(raw.get("accent", "#f0d060"))
        muted = QColor(raw.get("text_dim", "#7a7468"))
        # a date's marker is ACCENT if any of its events is enabled, dimmed
        # if every event on it is disabled
        states = month_markers(self._cal_visible_timers(), y, m)
        colors = {(y, m, day): accent if enabled else muted
                  for day, enabled in states.items()}
        for date in self._cal_formatted.keys() - colors.keys():
            self.cal.setDateTextFormat(QDate(*date), QTextCharFormat())
        for date, color in colors.items():
            if self._cal_formatted.get(date) == color:
                continue
            fmt = QTextCharFormat()
            fmt.setForeground(color)
            self.cal.setDateTextFormat(QDate(*date), fmt)
        self._cal_formatted = colors

    def _cal_make_item(self, t):
        repeat = tr(t.repeat.capitalize(), self.lang)
        sound = (tr("Random pool", self.lang) if t.sound_mode == SOUND_MODE_POOL
                 else t.sound)
        status = tr("On", self.lang) if t.enabled else tr("Paused", self.lang)
        item = QTreeWidgetItem([
            t.target.strftime("%H:%M"), t.name, repeat, sound,
            "On" if t.show_notification else "Off",
            "On" if t.show_in_top_bar else "Off",
            status,
        ])
        item.setData(0, Qt.ItemDataRole.UserRole, t.id)
        item.setData(0, int(Qt.ItemDataRole.UserRole) + 1, id(t))
        if not t.enabled:
            from PyQt6.QtGui import QColor
            muted = QColor("#8a8371")
            for col in range(item.columnCount()):
                item.setForeground(col, muted)
        return item

    def _cal_row_key(self, t):
        # Keep the object itself so two events with the same persisted ID
        # stay distinct, even when every visible field is identical.
        return (t, t.id, t.target, t.repeat, t.enabled, t.name, t.sound_mode,
                t.sound, t.show_notification, t.show_in_top_bar, self.lang)

    def _cal_refresh_list(self):
        events = timers_on_date(self._cal_visible_timers(), self._cal_selected_date())
        events.sort(key=lambda t: t.target)
        rows = [self._cal_row_key(t) for t in events]
        tree = self.cal_list
        keep = tree.currentItem()
        keep_id = keep.data(0, Qt.ItemDataRole.UserRole) if keep else None
        keep_object_id = (keep.data(0, int(Qt.ItemDataRole.UserRole) + 1)
                          if keep else None)
        with QSignalBlocker(tree):
            if rows != self._cal_rows:
                self._cal_sync_rows(rows)
                selected = next((i for i, t in enumerate(events)
                                 if id(t) == keep_object_id or
                                 (keep_object_id is None and t.id == keep_id)), None)
                tree.setCurrentItem(tree.topLevelItem(selected) if selected is not None else None)
            if keep_id is None and rows:
                tree.setCurrentItem(tree.topLevelItem(0))
        self._cal_update_buttons()

    def _cal_sync_rows(self, rows):
        # Walk backwards so removing an item never shifts the next old index.
        # Retain only unchanged items that are still in relative order.
        positions = {id(row[0]): i for i, row in enumerate(rows)}
        retained = set()
        boundary = len(rows)
        for old_index in reversed(range(len(self._cal_rows))):
            old = self._cal_rows[old_index]
            pos = positions.get(id(old[0]))
            if pos is not None and pos < boundary and old == rows[pos]:
                retained.add(pos)
                boundary = pos
            else:
                self.cal_list.takeTopLevelItem(old_index)
        for i, row in enumerate(rows):
            if i not in retained:
                self.cal_list.insertTopLevelItem(i, self._cal_make_item(row[0]))
        self._cal_rows = rows

    def _cal_page_changed(self, _y, _m):
        self._cal_refresh_markers()

    def _cal_selection_changed(self):
        self._cal_refresh_list()

    def _cal_goto_today(self):
        """Jump the calendar back to today's month/date."""
        from PyQt6.QtCore import QDate

        self.cal.setSelectedDate(QDate.currentDate())
        self.cal.showToday()
        self._cal_refresh_list()

    def _cal_update_buttons(self):
        item = self.cal_list.currentItem()
        has = item is not None
        for b in (self.cal_btn_edit, self.cal_btn_toggle, self.cal_btn_delete):
            b.setEnabled(has)
        if has:
            t = self._cal_selected()
            if t is not None:
                self.cal_btn_toggle.setText(
                    tr("Disable", self.lang) if t.enabled
                    else tr("Enable", self.lang))

    def _cal_signature(self):
        """Snapshot of everything the calendar tab mirrors from the model.

        The dialog re-renders the month markers and the event list only when
        this changes, so an open dialog tracks scheduler advances (collect_due
        rolling a timer) without rebuilding widgets on every idle tick.
        """
        return [(self._cal_row_key(t), t.repeat_anchor)
                for t in self._cal_visible_timers()]

    def _cal_refresh_if_changed(self):
        """Re-render the calendar tab when the model moved under it."""
        sig = self._cal_signature()
        if sig == self._cal_last_signature:
            return
        self._cal_last_signature = sig
        self._cal_refresh_markers()
        self._cal_refresh_list()

    def _cal_new(self):
        self._cal_editing_id = None
        self._cal_editing_object_id = None
        self.cal_name.clear()
        self.cal_desc.clear()
        self.cal_time.setTime(QDateTime.currentDateTime().time())
        self.cal_repeat.setCurrentIndex(0)
        self.cal_enabled.setChecked(True)
        self._cal_behavior.reset_defaults()
        self.cal_hint.setText("")
        self.btn_cal_commit.setText(tr("Add event", self.lang))

    def _cal_selected(self):
        item = self.cal_list.currentItem()
        if item is None:
            return None
        object_id = item.data(0, int(Qt.ItemDataRole.UserRole) + 1)
        if object_id is not None:
            found = next((t for t in self._cal_visible_timers()
                          if id(t) == object_id), None)
            if found is not None:
                return found
        tid = item.data(0, Qt.ItemDataRole.UserRole)
        return next((t for t in self._cal_visible_timers() if t.id == tid), None)

    def _cal_edit_selected(self):
        t = self._cal_selected()
        if t is None:
            return
        self._cal_editing_id = t.id
        self._cal_editing_object_id = id(t)
        # Bind the editor to the SERIES base date, not the occurrence row the
        # user happened to be viewing: editing a 31-Jan monthly series from
        # its 28-Feb occurrence must not re-anchor the series to 28 Feb.
        try:
            base = datetime.date.fromisoformat(t.repeat_anchor)
        except (TypeError, ValueError):
            base = t.target.date()
        self.cal.setSelectedDate(QDate(base.year, base.month, base.day))
        self.cal_name.setText(t.name)
        self.cal_desc.setText(t.description)
        self.cal_time.setTime(QDateTime.fromString(
            t.target.strftime("%H:%M"), "HH:mm").time())
        idx = self.cal_repeat.findData(t.repeat)
        if idx >= 0:
            self.cal_repeat.setCurrentIndex(idx)
        self.cal_enabled.setChecked(t.enabled)
        self._cal_behavior.load_timer(t)
        self.cal_hint.setText("")
        self.btn_cal_commit.setText(tr("Save event", self.lang))

    def _cal_commit(self):
        err = self._cal_behavior.validate()
        if err is not None:
            self._cal_behavior.select_bad_row()
            self.cal_hint.setText(err)
            return
        sel = self._cal_selected_date()
        h, mi = self.cal_time.time().hour(), self.cal_time.time().minute()
        target = datetime.datetime(sel.year, sel.month, sel.day, h, mi, 0)
        repeat = self.cal_repeat.currentData()
        kw = self._cal_behavior.timer_kwargs()
        if repeat in (REPEAT_MONTHLY, REPEAT_YEARLY):
            kw["repeat_anchor"] = sel.isoformat()
        kw["kind"] = KIND_CALENDAR
        kw["enabled"] = self.cal_enabled.isChecked()
        now = datetime.datetime.now()
        # Past-schedule rule: an ENABLED repeating event is rolled forward to
        # its next future occurrence (no retro-fire); an ENABLED one-shot in
        # the past is refused. Disabled events may stay historical.
        if self.cal_enabled.isChecked() and target <= now:
            if repeat == REPEAT_NONE:
                self.cal_hint.setText(tr(
                    "Event time is in the past; pick a future time or "
                    "disable the event.", self.lang))
                return
            kw["_normalize_past"] = True
        else:
            kw["_normalize_past"] = False
        if self._cal_editing_id:
            existing = next((t for t in self.main_win.timers
                            if (id(t) == self._cal_editing_object_id
                                or (self._cal_editing_object_id is None
                                    and t.id == self._cal_editing_id))), None)
            if existing is not None:
                existing.name = self.cal_name.text().strip() or tr("Event", self.lang)
                existing.description = self.cal_desc.text().strip()
                existing.target = target
                existing.repeat = repeat
                existing.kind = KIND_CALENDAR
                existing.show_notification = kw["show_notification"]
                existing.show_in_top_bar = kw["show_in_top_bar"]
                existing.sound_mode = kw["sound_mode"]
                existing.sound_rules = kw["sound_rules"]
                existing.sound = kw["sound"]
                existing.volume = kw["volume"]
                existing.color_mode = kw["color_mode"]
                existing.enabled = kw["enabled"]
                existing.repeat_anchor = kw.get("repeat_anchor") or target.date().isoformat()
                existing.fired = False
                if kw["_normalize_past"]:
                    existing.advance(now)
        else:
            normalize_past = kw.pop("_normalize_past", False)
            timer = Timer(
                name=self.cal_name.text().strip() or tr("Event", self.lang),
                description=self.cal_desc.text().strip(),
                target=target, repeat=repeat, **kw)
            if normalize_past:
                timer.advance(now)
            self.main_win.timers.append(timer)
        self._cal_new()
        self._timer_changed(alarm=False, calendar=True)

    def _cal_toggle_selected(self):
        t = self._cal_selected()
        if t is None:
            return
        if not t.enabled:
            now = datetime.datetime.now()
            if t.repeat == REPEAT_NONE and t.target <= now:
                self.cal_hint.setText(tr(
                    "Event time is in the past; pick a future time to "
                    "enable it.", self.lang))
                return
            if t.repeat != REPEAT_NONE and t.target <= now:
                t.advance(now)
        t.enabled = not t.enabled
        if t.enabled:
            t.fired = False
        self._timer_changed(alarm=False, calendar=True)

    def _cal_delete_selected(self):
        t = self._cal_selected()
        if t is None:
            return
        if self._cal_editing_object_id == id(t):
            self._cal_new()
        self.main_win.timers = [x for x in self.main_win.timers if x is not t]
        self._timer_changed(alarm=False, calendar=True)

    # ------------------------------------------------------------------
    def _preset_picked(self, idx):
        value = self.cb_preset.itemData(idx)
        if value:
            self.in_when.setText(value)

    def _preview(self, text):
        """Say what will happen before the user commits to it."""
        if not text.strip():
            self.lbl_hint.setText("")
            return
        target = resolve_target(text)
        if target is None:
            self.lbl_hint.setText(tr("Not a time I understand", self.lang))
            return
        rem = (target - datetime.datetime.now()).total_seconds()
        self.lbl_hint.setText(
            f"{target.strftime('%d.%m %H:%M')}   ({format_remaining(rem)})")

    def _form_timer(self, target=None):
        """Build a Timer from the current form values."""
        kw = self._behavior.timer_kwargs()
        repeat = self.cb_repeat.currentData()
        t = Timer(
            name=self.in_name.text().strip() or tr("Timer", self.lang),
            description=self.in_desc.text().strip(),
            target=target or datetime.datetime.now(),
            repeat=repeat,
            interval_minutes=self._interval_minutes(),
            **kw,
        )
        if repeat in (REPEAT_MONTHLY, REPEAT_YEARLY):
            t.repeat_anchor = t.target.date().isoformat()
        return t

    def _interval_minutes(self):
        # Preserve imported/legacy interval alarms when editing their name
        # or start date. New custom intervals belong to the Intervals tab.
        return getattr(self, "_editing_interval_minutes", 300)

    def test_now(self):
        """Fire a throwaway copy in 5s — sound and popup, nothing saved.

        Copies ALL behaviour the test needs (sound, volume, sound_mode, pool
        rules, show_notification, colour) so the preview is honest. It is
        never persisted. If Show notification is OFF the test still exercises
        sound-only behaviour — it does not force a popup on.
        """
        err = self._behavior.validate()
        if err is not None:
            self._behavior.select_bad_row()
            self.lbl_hint.setText(err)
            return
        self.main_win.test_timer_notification(self._form_timer(), _TEST_DELAY_S)
        self.lbl_hint.setText(
            tr("Test fires in {} seconds", self.lang).format(_TEST_DELAY_S))

    def _preview_sound(self, ref, volume):
        """EXPLICIT audition: play now, exactly once (Test, quick-sound, activation).

        CORE-005: every timer editor's audition now lands on this one dialog-wide
        policy instead of calling the sound manager directly, so acceptance,
        rejection and close can all invalidate it in one place.
        """
        if volume is None:
            return
        self._interval_preview.immediate(ref, volume, source="explicit")

    def _preview_selected(self, ref, volume):
        """COALESCED audition: a selection moved, audition it once it settles.

        A mouse pick emits ``currentIndexChanged`` and then ``activated``; a
        wheel drag emits only the former, many times. Debouncing plus
        replace-latest turns any of those into one preview of the final choice,
        and the controller's ``immediate`` preempts a still-queued one so the
        two halves of a single pick cannot overlap.
        """
        if volume is None:
            return
        self._interval_preview.schedule_selection(ref, volume, source="select")

    def _fill_sound_choices(self):
        """Delegates to the shared behaviour editor (built once per dialog)."""
        self._behavior._fill_sound_choices()

    def _select_sound(self, value):
        """Point the combo at a stored value, event name or `file:` alike."""
        self._behavior.select_sound(value)

    def _calendar_sheet(self):
        """One theme rule for every QCalendarWidget — the picker popup and the
        Calendar tab share it so the two giant QSS strings never drift."""
        try:
            from fastprompter.theme.themes import THEMES

            theme = THEMES.get(self.main_win.data.get("theme", "Default")) or {}
            c = dict(theme.get("raw_colors") or {})
        except Exception:
            c = {}
        bg = c.get("bg_text", "#1a1810")
        panel = c.get("bg_main", "#232018")
        fg = c.get("text_main", "#d4c89a")
        btn = c.get("btn_bg", "#332e22")
        edge = c.get("border_light", "#5a5040")
        accent = c.get("accent", "#f0d060")
        # Muted, non-acidic accent for strips/grid — the bright `accent` reads
        # as neon on a dark golden theme, so the calendar uses the softer
        # border tone instead of the raw highlight colour.
        soft = c.get("border_light", "#5a5040")
        return f"""
        QCalendarWidget QWidget {{ background: {panel}; color: {fg}; }}
        QCalendarWidget #qt_calendar_navigationbar {{
            background: {panel}; border: none; }}
        QCalendarWidget QAbstractItemView {{
            background: {bg}; color: {fg};
            selection-background-color: {accent}; selection-color: {panel};
            outline: none; }}
        QCalendarWidget QAbstractItemView:disabled {{ color: {edge}; }}
        QCalendarWidget QToolButton {{
            background: {btn}; color: {fg}; border: 1px solid {edge}; }}
        QCalendarWidget QToolButton::menu-indicator {{ image: none; }}
        QCalendarWidget QSpinBox {{
            background: {bg}; color: {fg}; border: 1px solid {edge}; }}
        QCalendarWidget QMenu {{ background: {panel}; color: {fg}; }}
        QCalendarWidget QHeaderView {{ background: {panel}; border: none; }}
        QCalendarWidget QHeaderView::section {{
            background: {panel}; color: {fg};
            border: none; border-bottom: 1px solid {soft}; padding: 2px; }}
        QCalendarWidget QTableView {{
            gridline-color: {soft}; selection-background-color: {accent}; }}
        """

    def _style_calendar_widget(self, cal):
        """Theme the Calendar-tab QCalendarWidget with the shared rule."""
        try:
            cal.setStyleSheet(self._calendar_sheet())
        except Exception:
            pass

    def _style_calendar_popup(self):
        """Theme the calendar popup, which the app stylesheet cannot reach.

        `setCalendarPopup(True)` builds a QCalendarWidget in its OWN top-level
        window, with its own QTableView, nav-bar buttons and month/year spin.
        None of those inherit the sheet this dialog copies from the main
        window, so the popup came up stock white inside a dark golden app —
        and so did the up/down arrows on the field itself.
        """
        sheet = self._calendar_sheet()
        self.date_time_picker.setStyleSheet(sheet)
        cal = self.date_time_picker.calendarWidget()
        if cal is not None:
            # The popup is a separate window: setting the sheet on the field
            # alone leaves it untouched.
            cal.setStyleSheet(sheet)

    def _use_picker_value(self):
        """Fill the text field with the picker's date/time in a readable format."""
        dt = self.date_time_picker.dateTime()
        # Format as "YYYY-MM-DD HH:MM" which is parseable by resolve_target
        text = dt.toString("yyyy-MM-dd HH:mm")
        self.in_when.setText(text)
        self.in_when.setFocus()

    def _quick_when(self, kind):
        """Resolve a quick-preset label to a concrete ISO moment."""
        now = datetime.datetime.now()
        if kind == "10m":
            target = now + datetime.timedelta(minutes=10)
        elif kind == "1h":
            target = now + datetime.timedelta(hours=1)
        elif kind == "tonight":
            target = now.replace(hour=22, minute=0, second=0, microsecond=0)
            if target <= now:
                target += datetime.timedelta(days=1)
        elif kind == "tomorrow":
            target = (now + datetime.timedelta(days=1)).replace(
                hour=9, minute=0, second=0, microsecond=0)
        else:
            return None
        return target.strftime("%Y-%m-%d %H:%M")

    def _quick_pick(self, kind):
        """One-click preset: write a concrete parseable moment, show the
        preview, and sync the calendar picker so the two cannot disagree."""
        text = self._quick_when(kind)
        if not text:
            return
        self.in_when.setText(text)
        from PyQt6.QtCore import QDateTime
        self.date_time_picker.setDateTime(
            QDateTime.fromString(text, "yyyy-MM-dd HH:mm"))
        self._preview(text)
        self.in_when.setFocus()

    def commit(self):
        """Add a new timer, or save the one being edited."""
        err = self._behavior.validate()
        if err is not None:
            self._behavior.select_bad_row()
            self.lbl_hint.setText(err)
            return
        text = self.in_when.text().strip()
        target = resolve_target(text)
        if target is None:
            self.lbl_hint.setText(tr("Not a time I understand", self.lang))
            self.in_when.setFocus()
            return

        if self._editing_id:
            existing = next((t for t in self.main_win.timers
                             if (t.kind == KIND_ALARM
                                 and (id(t) == self._editing_object_id
                                      or (self._editing_object_id is None
                                          and t.id == self._editing_id)))), None)
            if existing is not None:
                form = self._form_timer(target)
                # A monthly/yearly timer whose SCHEDULING DATE did not change
                # keeps its original series anchor: changing the name of a
                # 31-Jan series from its 28-Feb occurrence must not re-anchor
                # the series to 28 Feb. A deliberately new date re-anchors.
                if (form.repeat in (REPEAT_MONTHLY, REPEAT_YEARLY)
                        and self._editing_original_target is not None
                        and form.target.date() == self._editing_original_target.date()):
                    form.repeat_anchor = (self._editing_original_anchor
                                          or form.repeat_anchor)
                existing.name = form.name
                existing.description = form.description
                existing.target = target
                existing.repeat = form.repeat
                existing.sound = form.sound
                existing.volume = form.volume
                existing.color_mode = form.color_mode
                existing.interval_minutes = form.interval_minutes
                existing.kind = form.kind
                existing.show_notification = form.show_notification
                existing.show_in_top_bar = form.show_in_top_bar
                existing.sound_mode = form.sound_mode
                existing.sound_rules = form.sound_rules
                existing.repeat_anchor = form.repeat_anchor
                if form.repeat == REPEAT_INTERVAL:
                    # the edit text names the window START; the timer's
                    # target is the first FUTURE reset (start + k*period),
                    # never the start itself — name-only edits keep the
                    # series exactly where it was
                    step = datetime.timedelta(minutes=existing.interval_minutes)
                    existing.target = target + step
                    while existing.target <= datetime.datetime.now():
                        existing.target += step
                else:
                    existing.target = target
                    existing.advance()
                existing.fired = False        # re-arm after an edit
            target_id = self._editing_id
        else:
            new_timer = self._form_timer(target)
            self.main_win.timers.append(new_timer)
            target_id = new_timer.id

        self.clear_form()
        self._timer_changed(alarm=True, calendar=False, select_id=target_id)

    def _timer_changed(self, *, alarm=True, calendar=True, select_id=None):
        """One canonical post-mutation path: persist + refresh + top bar.

        Every mutation previously repeated the save/refresh glue in its own
        way — one refreshed the list but not the markers, another saved while
        the top-bar label waited for the next 1s tick. Everything lands here.
        """
        self.main_win.save_timers_to_data()
        if alarm:
            self.refresh(select_id=select_id)
        if calendar:
            self._cal_last_signature = self._cal_signature()
            self._cal_refresh_markers()
            self._cal_refresh_list()
        upd = getattr(self.main_win, "_update_timer_label", None)
        if callable(upd):
            upd()

    def clear_form(self):
        self._editing_interval_minutes = 300
        interval_index = self.cb_repeat.findData(REPEAT_INTERVAL)
        if interval_index >= 0:
            self.cb_repeat.removeItem(interval_index)
        self._editing_id = None
        self._editing_object_id = None
        self._editing_original_target = None
        self._editing_original_anchor = None
        self.in_name.clear()
        self.in_desc.clear()
        self.in_when.clear()
        self.lbl_hint.setText("")
        self._behavior.reset_defaults()
        self.btn_commit.setText(tr("Add", self.lang))
        self.in_name.setFocus()

    def _selected(self):
        item = self.list.currentItem()
        if item is None:
            return None
        object_id = item.data(0, int(Qt.ItemDataRole.UserRole) + 1)
        if object_id is not None:
            found = next((t for t in self.main_win.timers
                          if t.kind == KIND_ALARM and id(t) == object_id), None)
            if found is not None:
                return found
        tid = item.data(0, Qt.ItemDataRole.UserRole)
        return next((t for t in self.main_win.timers
                     if t.kind == KIND_ALARM and t.id == tid), None)

    def edit_selected(self):
        t = self._selected()
        if t is None:
            return
        self._editing_id = t.id
        self._editing_object_id = id(t)
        self._editing_original_target = t.target
        self._editing_original_anchor = t.repeat_anchor
        self.in_name.setText(t.name)
        self.in_desc.setText(t.description)
        if t.repeat == REPEAT_INTERVAL and getattr(t, "interval_minutes", 0):
            self._editing_interval_minutes = max(1, t.interval_minutes)
            if self.cb_repeat.findData(REPEAT_INTERVAL) < 0:
                self.cb_repeat.addItem(tr("Interval", self.lang), REPEAT_INTERVAL)
            start_time = t.target - datetime.timedelta(minutes=t.interval_minutes)
            self.in_when.setText(start_time.strftime("%Y-%m-%d %H:%M"))
        else:
            # an absolute date+time, never a bare HH:MM: on commit the bare
            # form re-resolves to today/tomorrow and silently drags a
            # months-away alarm back into this week
            self.in_when.setText(t.target.strftime("%Y-%m-%d %H:%M"))
        idx = self.cb_repeat.findData(t.repeat)
        if idx >= 0:
            self.cb_repeat.setCurrentIndex(idx)
        self._behavior.load_timer(t)
        self.btn_commit.setText(tr("Save", self.lang))
        self.lbl_hint.setText(
            tr("Editing '{}' - change the time and press Save", self.lang).format(t.name))

    def toggle_selected(self):
        t = self._selected()
        if t is None:
            return
        t.enabled = not t.enabled
        if t.enabled:
            t.fired = False
        self._timer_changed(alarm=True, calendar=False)

    def snooze_selected(self):
        t = self._selected()
        if t is None:
            return
        t.snooze(10)
        self._timer_changed(alarm=True, calendar=False)

    def subtract_selected(self):
        t = self._selected()
        if t is None:
            return
        t.shift(-10)
        self._timer_changed(alarm=True, calendar=False)

    def remove_selected(self):
        t = self._selected()
        if t is None:
            return
        if self._editing_object_id == id(t):
            self.clear_form()
        self.main_win.timers = [x for x in self.main_win.timers if x is not t]
        self._timer_changed(alarm=True, calendar=False)

    def _update_buttons(self):
        t = self._selected()
        has = t is not None
        for b in (self.btn_edit, self.btn_toggle, self.btn_snooze, self.btn_subtract, self.btn_remove):
            b.setEnabled(has)
        if has:
            self.btn_toggle.setText(
                tr("Enable", self.lang) if not t.enabled else tr("Disable", self.lang))

    def refresh(self, select_id=None):
        """1 Hz periodic: only refresh the VISIBLE tab's work (PERF-003).

        External callers (
        `_timer_changed` with ``select_id``) trigger a full catch-up for
        all tabs via ``_refresh_all`` instead.
        """
        if select_id is not None:
            self._refresh_all(select_id)
            return
        page = self.tabs.currentWidget() if hasattr(self, "tabs") else None
        callback = getattr(page, "_timer_refresh", None)
        if callable(callback):
            callback()

    def _refresh_interval_tab(self):
        if hasattr(self, "interval_clock"):
            self.interval_clock.sync()

    def _refresh_all(self, select_id=None):
        """Full catch-up refresh for all tabs (tab switch, mutation)."""
        if hasattr(self, "lbl_pomo_clock"):
            self._refresh_pomo()
        if hasattr(self, "interval_clock"):
            self.interval_clock.sync()
        self._refresh_alarms(select_id)
        self._cal_refresh_if_changed()
        self._refresh_temp_tab()

    def _update_alarm_item(self, item, t, tail, color):
        # No countdown work should trigger date formatting or re-translation.
        details = (t.id, t.name, t.repeat, t.target, t.description, t.sound_mode,
                   len(t.sound_rules), t.sound, t.volume, t.show_notification,
                   t.show_in_top_bar, self.lang)
        changed = getattr(item, "_details", None) != details
        if changed:
            item._details = details
            when = t.target.strftime("%d.%m %H:%M")
            repeat = "" if t.repeat == "once" else f" ({t.repeat})"
            item.setText(0, f"{t.name}{repeat}")
            item.setText(1, when)
            item.setData(0, Qt.ItemDataRole.UserRole, t.id)
            item.setData(0, int(Qt.ItemDataRole.UserRole) + 1, id(t))
            sound = (tr("Random pool: {} rules", self.lang).format(len(t.sound_rules))
                     if t.sound_mode == SOUND_MODE_POOL
                     else f"{tr('Sound', self.lang)}: {t.sound}  vol {t.volume}")
            header = [t.name, t.description, when] if t.description else [t.name, when]
            item._tip_start = "\n".join(header)
            item._tip_end = "\n".join([
                sound,
                f"{tr('Notification', self.lang)}: {'On' if t.show_notification else 'Off'}",
                f"{tr('Top bar', self.lang)}: {'On' if t.show_in_top_bar else 'Off'}",
            ])
        if changed or item._tail != tail:
            item._tail = tail
            item.setText(2, tail)
            tip = f"{item._tip_start}  ({tail})\n{item._tip_end}"
            for column in range(3):
                item.setToolTip(column, tip)
        if getattr(item, "_color", None) != color:
            item._color = color
            brush = QBrush(QColor(color)) if color is not None else QBrush()
            for column in range(3):
                item.setForeground(column, brush)

    def _refresh_alarms(self, select_id=None, *, now=None):
        timers = sorted((t for t in self.main_win.timers
                         if t.kind == KIND_ALARM and not getattr(t, "temporary", False)),
                        key=lambda t: t.target)
        display = alarm_display(timers, now or datetime.datetime.now(),
                                tr("paused", self.lang), tr("done", self.lang))
        rebuild = (len(self._alarm_rows) != len(timers)
                   or any(old is not t for (old, _), t in zip(self._alarm_rows, timers)))
        if rebuild:
            keep = self.list.currentItem()
            keep_id = select_id or (keep.data(0, Qt.ItemDataRole.UserRole) if keep else None)
            keep_object_id = (keep.data(0, int(Qt.ItemDataRole.UserRole) + 1)
                              if keep and select_id is None else None)
            with QSignalBlocker(self.list):
                self.list.clear()
                self._alarm_rows = [(t, QTreeWidgetItem()) for t in timers]
                for (t, item), (tail, color) in zip(self._alarm_rows, display, strict=True):
                    self._update_alarm_item(item, t, tail, color)
                self.list.addTopLevelItems([item for _, item in self._alarm_rows])
                for t, item in self._alarm_rows:
                    if id(t) == keep_object_id or (keep_object_id is None and t.id == keep_id):
                        self.list.setCurrentItem(item)
        else:
            for (t, item), (tail, color) in zip(self._alarm_rows, display, strict=True):
                self._update_alarm_item(item, t, tail, color)
            if select_id:
                selected = next((item for t, item in self._alarm_rows if t.id == select_id), None)
                if selected is not None:
                    self.list.setCurrentItem(selected)
        self._update_buttons()

    def _sync_temp_settings(self):
        """Hand the temp-timer settings to the owner, once per dialog."""
        if getattr(self, "_temp_synced", False):
            return
        if (hasattr(self, "_temp_behavior")
                and hasattr(self.main_win, "configure_temp_timer")):
            self._temp_synced = True
            self.main_win.configure_temp_timer(self._temp_settings())

    def _finish_dialog_lifecycle(self):
        self._sync_temp_settings()
        tick = getattr(self, "_tick", None)
        if tick is not None:
            tick.stop()
        # CORE-005: accept() and reject() only HIDE this dialog, so stopping the
        # tick alone left a queued audition alive; it could fire minutes later
        # against a hidden dialog, or against the widgets of a profile the user
        # had already left. Cancel the pending preview and stop whatever is
        # still auditioning on the PREVIEW bus. Real timer alerts live on
        # Bus.ALERT and are untouched.
        preview = getattr(self, "_interval_preview", None)
        if preview is not None:
            preview.cancel()
        try:
            self.main_win.sound_manager.cancel_preview()
        except Exception:
            pass

    def done(self, result):
        """Every finish routes through here: stop the tick, then sync once.

        ``accept``/``reject`` only HIDE the dialog, so the 1 Hz tick would keep
        running against hidden widgets; ``close`` arrives as ``closeEvent``.  The
        sync is idempotent, so a finish followed by a close still reports the
        settings exactly once.
        """
        if result == QDialog.DialogCode.Accepted and getattr(
                self, "interval_in_name", None) is not None and self.isVisible():
            if self._interval_is_dirty() and not self._interval_confirm_leave_current():
                return
        self._finish_dialog_lifecycle()
        super().done(result)

    def closeEvent(self, event):
        if getattr(self, "interval_in_name", None) is not None and self.isVisible():
            if self._interval_is_dirty() and not self._interval_confirm_leave_current():
                event.ignore()
                return
        self._finish_dialog_lifecycle()
        # T-1517: no stale preview callback may fire after the widget is gone.
        # CORE-005 keeps this explicit (the lifecycle helper above already
        # cancels too; cancel() is idempotent) so a close can never depend on
        # which terminal path happened to run first.
        self._interval_preview.cancel()
        super().closeEvent(event)


    # ------------------------------------------------------------------
    # Shared interval notification tab methods
    def _build_interval_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(4)

        # Split into Left Column (Rules + Dial) and Right Column (Settings Form)
        mid_layout = QHBoxLayout()
        mid_layout.setSpacing(6)

        # Left Column: Periodic Rules List + Analog Clock + Presets
        clock_box = QGroupBox(tr("Periodic Reminders & Dial", self.lang).replace("&", "&&"))
        clock_box_lay = QVBoxLayout(clock_box)
        clock_box_lay.setContentsMargins(6, 6, 6, 6)
        clock_box_lay.setSpacing(3)

        self.interval_list = QTreeWidget()
        self.interval_list.setHeaderLabels([
            tr("Enabled", self.lang),
            tr("Name", self.lang),
            tr("Active Hours", self.lang),
            tr("Every", self.lang),
            tr("Sound", self.lang),
        ])
        self.interval_list.setRootIsDecorated(False)
        self.interval_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.interval_list.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.interval_list.setAllColumnsShowFocus(True)
        self.interval_list.setAlternatingRowColors(True)
        self.interval_list.setMinimumHeight(90)
        self.interval_list.setMaximumHeight(130)
        self.interval_list.setToolTip(tr(
            "One row per reminder. Click to edit it.\n"
            "Higher reminders take priority when schedules overlap.",
            self.lang))
        header = self.interval_list.header()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.interval_list.setColumnWidth(0, 62)
        self.interval_list.setColumnWidth(3, 62)
        self.interval_list.setColumnWidth(4, 96)
        self.interval_list.setDragEnabled(True)
        self.interval_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.interval_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.interval_list.setDropIndicatorShown(True)
        self.interval_list.itemDoubleClicked.connect(self._interval_on_item_double_clicked)
        self.interval_list.currentItemChanged.connect(
            lambda cur, prev: self._interval_on_current_changed(cur, prev))
        try:
            self.interval_list.model().rowsMoved.connect(self._interval_reorder)
        except Exception:
            pass
        clock_box_lay.addWidget(self.interval_list)

        self.interval_quick_toggle = QCheckBox(tr("Selected reminder enabled", self.lang))
        self.interval_quick_toggle.setToolTip(tr(
            "Toggles ONLY the selected reminder's enabled state and saves it "
            "immediately. Other staged form edits are left alone.",
            self.lang))
        self.interval_quick_toggle.setEnabled(False)
        self.interval_quick_toggle.clicked.connect(self._interval_toggle_selected_enabled)
        clock_box_lay.addWidget(self.interval_quick_toggle)

        list_btns = QHBoxLayout()
        list_btns.setSpacing(3)
        self.interval_btn_new = QPushButton(tr("+ New", self.lang))
        self.interval_btn_new.setToolTip(tr("Create a new, independent reminder", self.lang))
        self.interval_btn_new.clicked.connect(self._interval_new)
        list_btns.addWidget(self.interval_btn_new)

        self.interval_btn_delete = QPushButton(tr("Delete", self.lang))
        self.interval_btn_delete.setToolTip(tr("Delete only the selected reminder", self.lang))
        self.interval_btn_delete.clicked.connect(self._interval_delete)
        list_btns.addWidget(self.interval_btn_delete)

        self.interval_btn_reset_selected = QPushButton(tr("Reset Selected", self.lang))
        self.interval_btn_reset_selected.setToolTip(tr(
            "Restore the selected reminder to its original preset values.\n"
            "Only available when the reminder still matches a canonical preset.",
            self.lang))
        self.interval_btn_reset_selected.clicked.connect(self._interval_reset_selected)
        list_btns.addWidget(self.interval_btn_reset_selected)

        self.interval_btn_defaults = QPushButton(tr("Reset All to Defaults", self.lang))
        self.interval_btn_defaults.setToolTip(tr(
            "Replace the WHOLE reminder collection with the default 24h Chime "
            "preset (four daypart chimes, volume 0.05).\n"
            "Custom reminders are destroyed; you are asked to confirm.",
            self.lang))
        self.interval_btn_defaults.clicked.connect(self._interval_reset_defaults)
        list_btns.addWidget(self.interval_btn_defaults)

        self.interval_btn_presets = QPushButton(tr("Presets…", self.lang))
        self.interval_btn_presets.setToolTip(tr(
            "Add a preset reminder, or replace all reminders with a preset",
            self.lang))
        self.interval_btn_presets.clicked.connect(self._interval_show_presets_menu)
        list_btns.addWidget(self.interval_btn_presets)
        clock_box_lay.addLayout(list_btns)

        self.interval_clock = BigAnalogClock(self.main_win, self, size=120)
        self.interval_clock.intervalChanged.connect(self._on_clock_interval_picked)
        clock_box_lay.addWidget(self.interval_clock, 0, Qt.AlignmentFlag.AlignCenter)

        pills_grid = QGridLayout()
        pills_grid.setSpacing(2)
        quick_intervals = [(15, "15m"), (30, "30m"), (45, "45m"), (60, "🔔 1h (:00)"), (120, "2h (:00)"), (240, "4h (:00)")]
        for idx, (mins, lbl) in enumerate(quick_intervals):
            btn = QPushButton(lbl)
            btn.setFixedHeight(20)
            btn.clicked.connect(lambda _=False, m=mins: self._set_interval_minutes(m))
            pills_grid.addWidget(btn, idx // 3, idx % 3)
        clock_box_lay.addLayout(pills_grid)
        clock_box_lay.addStretch(1)
        mid_layout.addWidget(clock_box, 1)

        # Right Column: Rich Interval Settings Form
        form_box = QGroupBox(tr("Interval Configuration", self.lang))
        self.interval_form_box = form_box
        form_lay = QVBoxLayout(form_box)
        form_lay.setContentsMargins(6, 6, 6, 6)
        form_lay.setSpacing(3)

        # Row 0: contextual heading + unsaved-changes indicator
        head = QHBoxLayout()
        head.setSpacing(6)
        self.interval_lbl_editing = QLabel(tr("Editing: (no reminder selected)", self.lang))
        self.interval_lbl_editing.setStyleSheet("font-weight: bold;")
        head.addWidget(self.interval_lbl_editing, 1)
        self.interval_lbl_dirty = QLabel("")
        self.interval_lbl_dirty.setToolTip(tr("This reminder has unsaved changes", self.lang))
        head.addWidget(self.interval_lbl_dirty)
        form_lay.addLayout(head)

        # Row 1: Name + Enabled checkbox
        r1 = QHBoxLayout()
        r1.setSpacing(4)
        r1.addWidget(QLabel(tr("Name:", self.lang)))
        self.interval_in_name = QLineEdit()
        self.interval_in_name.setPlaceholderText(tr("Reminder name", self.lang))
        r1.addWidget(self.interval_in_name, 1)

        self.interval_in_enabled = QCheckBox(tr("Enabled", self.lang))
        self.interval_in_enabled.setChecked(True)
        r1.addWidget(self.interval_in_enabled)
        form_lay.addLayout(r1)

        # Row 2: Duration + Mode
        r2 = QHBoxLayout()
        r2.setSpacing(4)
        r2.addWidget(QLabel(tr("Interval:", self.lang)))
        self.interval_in_minutes = QSpinBox()
        self.interval_in_minutes.setRange(1, 10080)
        self.interval_in_minutes.setValue(60)
        self.interval_in_minutes.setSuffix(tr(" min", self.lang))
        self.interval_in_minutes.valueChanged.connect(self._on_spin_interval_changed)
        r2.addWidget(self.interval_in_minutes)

        r2.addWidget(QLabel(tr("Mode:", self.lang)))
        self.interval_cb_align = QComboBox()
        self.interval_cb_align.addItem(tr("Exact New Hour / Clock Boundary (:00)", self.lang), "clock")
        self.interval_cb_align.addItem(tr("Elapsed Timer from Start", self.lang), "elapsed")
        self.interval_cb_align.currentIndexChanged.connect(
            lambda *_: self.interval_clock.set_interval(self.interval_in_minutes.value(), self.interval_cb_align.currentData() or "clock"))
        r2.addWidget(self.interval_cb_align, 1)
        form_lay.addLayout(r2)

        # Row 3: Active Hours Window
        r3 = QHBoxLayout()
        r3.setSpacing(4)
        self.interval_cb_allday = QCheckBox(tr("All Day (24/7)", self.lang))
        self.interval_cb_allday.setChecked(True)
        r3.addWidget(self.interval_cb_allday)

        r3.addWidget(QLabel(tr("From:", self.lang)))
        self.interval_time_start = QTimeEdit()
        self.interval_time_start.setDisplayFormat("HH:mm")
        self.interval_time_start.setTime(_minute_to_time(0))
        self.interval_time_start.setEnabled(False)
        r3.addWidget(self.interval_time_start)

        r3.addWidget(QLabel(tr("To:", self.lang)))
        self.interval_time_end = QTimeEdit()
        self.interval_time_end.setDisplayFormat("HH:mm")
        self.interval_time_end.setTime(_minute_to_time(1439))
        self.interval_time_end.setEnabled(False)
        r3.addWidget(self.interval_time_end)

        self.interval_cb_allday.toggled.connect(lambda on: (
            self.interval_time_start.setEnabled(not on),
            self.interval_time_end.setEnabled(not on)
        ))
        form_lay.addLayout(r3)

        # Row 4: Sound + Volume + Test Sound
        r4 = QHBoxLayout()
        r4.setSpacing(4)
        r4.addWidget(QLabel(tr("Sound:", self.lang)))
        self.interval_in_sound = QComboBox()
        self.interval_in_sound.setMaxVisibleItems(20)
        self._fill_interval_sound_choices()
        self._suppress_interval_preview = False
        self.interval_in_sound.currentIndexChanged.connect(
            self._on_interval_sound_changed)
        self.interval_in_sound.activated.connect(self._interval_on_sound_activated)
        r4.addWidget(self.interval_in_sound, 1)

        r4.addWidget(QLabel(tr("Vol:", self.lang)))
        self.interval_in_volume = QDoubleSpinBox()
        self.interval_in_volume.setRange(0.0, 1.0)
        self.interval_in_volume.setDecimals(2)
        self.interval_in_volume.setSingleStep(0.01)
        self.interval_in_volume.setValue(0.05)
        r4.addWidget(self.interval_in_volume)

        self.interval_btn_test = QPushButton(tr("Test", self.lang))
        self.interval_btn_test.clicked.connect(self._interval_test_sound)
        r4.addWidget(self.interval_btn_test)
        form_lay.addLayout(r4)

        # Row 5: 10 Quick Favorite Sounds Bar
        form_lay.addWidget(QLabel(tr("Quick Sounds:", self.lang)))
        self.interval_quick_bar = QWidget()
        iqb_lay = QGridLayout(self.interval_quick_bar)
        iqb_lay.setContentsMargins(0, 0, 0, 0)
        iqb_lay.setSpacing(2)
        form_lay.addWidget(self.interval_quick_bar)
        self._interval_quick_buttons = []
        self._rebuild_interval_quick_bar()

        # Row 6: Popups / Top bar toggles
        r6 = QHBoxLayout()
        r6.setSpacing(6)
        self.interval_in_notify = QCheckBox(tr("Show notification popup", self.lang))
        self.interval_in_notify.setChecked(False)
        r6.addWidget(self.interval_in_notify)

        self.interval_in_topbar = QCheckBox(tr("Show in top bar", self.lang))
        self.interval_in_topbar.setChecked(False)
        r6.addWidget(self.interval_in_topbar)
        r6.addStretch(1)
        form_lay.addLayout(r6)

        self.interval_btn_save = QPushButton(tr("Save Changes", self.lang))
        self.interval_btn_save.setToolTip(tr("Save changes to the selected reminder only", self.lang))
        self.interval_btn_save.clicked.connect(self._interval_save)
        self.interval_btn_revert = QPushButton(tr("Revert", self.lang))
        self.interval_btn_revert.setToolTip(tr(
            "Discard unsaved changes to the selected reminder", self.lang))
        self.interval_btn_revert.clicked.connect(self._interval_revert)
        save_row = QHBoxLayout()
        save_row.setSpacing(4)
        save_row.addWidget(self.interval_btn_save, 1)
        save_row.addWidget(self.interval_btn_revert)
        form_lay.addLayout(save_row)
        form_lay.addStretch(1)

        mid_layout.addWidget(form_box, 1)
        lay.addLayout(mid_layout)

        # Bottom Actions Bar
        btns = QHBoxLayout()
        btns.addStretch(1)
        btn_close = QPushButton(tr("Close", self.lang))
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        lay.addLayout(btns)

        page._timer_refresh = self._refresh_interval_tab
        self._interval_tab_index = self.tabs.addTab(
            page, tr("Interval Notifications", self.lang))
        self._interval_wire_dirty_tracking()
        self._interval_reload()

    def _fill_interval_sound_choices(self):
        self.interval_in_sound.clear()
        for disp, ref in self._sound_inventory():
            self.interval_in_sound.addItem(disp, ref)

    def _quick_bar_slots(self):
        saved = getattr(self.main_win, "data", {}).get("sound_quick_bar") if hasattr(self.main_win, "data") else None
        return _normalize_quick_bar_slots(saved)

    def _save_quick_bar_slots(self, slots):
        if hasattr(self.main_win, "data") and isinstance(self.main_win.data, dict):
            self.main_win.data["sound_quick_bar"] = list(slots)
            self.main_win.mark_dirty()

    def _rebuild_interval_quick_bar(self):
        lay = self.interval_quick_bar.layout()
        while self._interval_quick_buttons:
            self._interval_quick_buttons.pop().deleteLater()
        slots = self._quick_bar_slots()
        for idx, ref in enumerate(slots):
            label = ref[5:] if ref.startswith("file:") else ref
            if label.lower().endswith(".wav"):
                label = label[:-4]
            btn = QPushButton(label or "-")
            btn.setFixedHeight(20)
            btn.setToolTip(tr(
                "Click: pick '{}' & preview.\nRight-click: store current sound here.",
                self.lang).format(label))
            btn.clicked.connect(lambda _=False, r=ref: self._interval_quick_pick(r))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda _pos, i=idx: self._interval_quick_store(i))
            lay.addWidget(btn, idx // 5, idx % 5)
            self._interval_quick_buttons.append(btn)

    def _interval_quick_pick(self, ref):
        self._interval_set_sound(ref)
        self._interval_test_sound()

    def _interval_quick_store(self, idx):
        ref = self.interval_in_sound.currentData()
        if not ref:
            return
        slots = self._quick_bar_slots()
        if 0 <= idx < len(slots):
            slots[idx] = ref
            self._save_quick_bar_slots(slots)
            if hasattr(self, "_behavior") and hasattr(self._behavior, "_rebuild_quick_bar"):
                self._behavior._rebuild_quick_bar()
            self._rebuild_interval_quick_bar()

    def _on_clock_interval_picked(self, mins):
        self.interval_in_minutes.setValue(mins)

    def _set_interval_minutes(self, mins):
        self.interval_in_minutes.setValue(mins)
        if mins >= 60 and mins % 60 == 0:
            idx = self.interval_cb_align.findData("clock")
            if idx >= 0:
                self.interval_cb_align.setCurrentIndex(idx)
        align = self.interval_cb_align.currentData() or "clock"
        self.interval_clock.set_interval(mins, align)

    def _on_spin_interval_changed(self, mins):
        align = self.interval_cb_align.currentData() or "clock"
        self.interval_clock.set_interval(mins, align)

    def _on_interval_sound_changed(self, _i):
        # T-1517: a selection change (mouse or arrow/wheel) schedules ONE
        # coalesced preview. currentIndexChanged fires for programmatic
        # loads too, which are silenced by _suppress_interval_preview so they
        # never audition while the form is being populated.
        if getattr(self, "_suppress_interval_preview", False):
            return
        ref = self.interval_in_sound.currentData()
        if not ref:
            return
        vol = self.interval_in_volume.value()
        self._interval_preview.schedule_selection(ref, vol, source="select")

    def _interval_on_sound_activated(self, _i):
        # T-1517: activated fires once per explicit user pick (confirm/Enter
        # on a combo item). Play immediately, exactly once -- the
        # currentIndexChanged route above is debounced and coalesced, not a
        # second parallel preview.
        ref = self.interval_in_sound.currentData()
        if not ref:
            return
        vol = self.interval_in_volume.value()
        self._interval_preview.immediate(ref, vol, source="explicit")

    def _interval_test_sound(self):
        # T-1517: the Test button and the quick-sound bar both want exactly
        # one immediate audition through the controller's replace-latest gate.
        ref = self.interval_in_sound.currentData() or "newday"
        vol = self.interval_in_volume.value()
        try:
            self._interval_preview.immediate(ref, vol, source="explicit")
        except Exception:
            pass

    def _interval_set_sound(self, ref):
        self._suppress_interval_preview = True
        try:
            _set_combo_sound(self.interval_in_sound, ref)
        finally:
            self._suppress_interval_preview = False

    # ------------------------------------------------------------------
    # Interval rule store access (ONE authoritative mutation path)
    #
    # Identity is the stable logical rule id, never id(dict). The main
    # window owns the store; these helpers prefer its explicit operations
    # and fall back to the stored list for simplified test doubles.
    def _interval_rules(self):
        """Authoritative stored rule list (healed by the main window).

        The production getter returns the stored list itself, so its dicts
        are persistent objects. A backend that returns freshly cloned dicts
        is still supported: every mutation below resolves the rule again by
        stable id against ``main_win.data``.
        """
        meth = getattr(self.main_win, "_interval_notifs", None)
        if callable(meth):
            return meth()
        rules = getattr(self.main_win, "data", {}).get("interval_notifs")
        if not isinstance(rules, list):
            rules = []
            if hasattr(self.main_win, "data") and isinstance(self.main_win.data, dict):
                self.main_win.data["interval_notifs"] = rules
        return rules

    def _interval_mark_dirty(self):
        """Persist-mark the interval domain, tolerating narrow test doubles."""
        marker = getattr(self.main_win, "mark_dirty", None)
        if not callable(marker):
            return
        try:
            marker("settings")
        except TypeError:
            try:
                marker()
            except Exception:
                pass
        except Exception:
            pass

    def _interval_data_list(self):
        """The mutable list inside ``main_win.data`` (fallback store)."""
        data = getattr(self.main_win, "data", None)
        if isinstance(data, dict):
            rules = data.get("interval_notifs")
            if not isinstance(rules, list):
                rules = list(self._interval_rules())
                data["interval_notifs"] = rules
            return rules
        return self._interval_rules()

    def _interval_find(self, rule_id):
        if not isinstance(rule_id, str) or not rule_id:
            return None
        meth = getattr(self.main_win, "interval_rule_get", None)
        if callable(meth):
            try:
                found = meth(rule_id)
                if isinstance(found, dict):
                    return found
            except Exception:
                pass
        for rule in self._interval_data_list():
            if isinstance(rule, dict) and rule.get("id") == rule_id:
                return rule
        return None

    def _interval_update(self, rule_id, fields):
        meth = getattr(self.main_win, "interval_rule_update", None)
        if callable(meth):
            try:
                if meth(rule_id, fields):
                    return True
            except Exception:
                pass
        rule = self._interval_find(rule_id)
        if rule is None:
            return False
        rule.update(fields)
        if hasattr(self.main_win, "mark_dirty"):
            self._interval_mark_dirty()
        return True

    def _interval_add(self, fields):
        import uuid

        meth = getattr(self.main_win, "interval_rule_add", None)
        if callable(meth):
            try:
                rid = meth(fields)
                if isinstance(rid, str) and rid:
                    return rid
            except Exception:
                pass
        rules = self._interval_data_list()
        existing = {r.get("id") for r in rules if isinstance(r, dict)}
        rid = fields.get("id")
        if not isinstance(rid, str) or not rid or rid in existing:
            rid = "interval_" + uuid.uuid4().hex[:8]
            while rid in existing:
                rid = "interval_" + uuid.uuid4().hex[:8]
        rule = dict(fields)
        rule["id"] = rid
        rules.append(rule)
        if hasattr(self.main_win, "mark_dirty"):
            self._interval_mark_dirty()
        return rid

    def _interval_delete_rule(self, rule_id):
        meth = getattr(self.main_win, "interval_rule_delete", None)
        if callable(meth):
            try:
                if meth(rule_id):
                    return True
            except Exception:
                pass
        rules = self._interval_data_list()
        for idx, rule in enumerate(rules):
            if isinstance(rule, dict) and rule.get("id") == rule_id:
                del rules[idx]
                if hasattr(self.main_win, "mark_dirty"):
                    self._interval_mark_dirty()
                return True
        return False

    def _interval_apply_order(self, rule_ids):
        meth = getattr(self.main_win, "interval_rule_reorder", None)
        if callable(meth):
            try:
                if meth(rule_ids):
                    return True
            except Exception:
                pass
        rules = self._interval_data_list()
        by_id = {r.get("id"): r for r in rules if isinstance(r, dict)}
        ordered = [by_id[rid] for rid in rule_ids if rid in by_id]
        used = {rid for rid in rule_ids if rid in by_id}
        ordered.extend(r for r in rules if r.get("id") not in used)
        if len(ordered) != len(rules):
            return False
        rules[:] = ordered
        if hasattr(self.main_win, "mark_dirty"):
            self._interval_mark_dirty()
        return True

    # ---- form state / dirty tracking ---------------------------------
    @staticmethod
    def _sound_key(ref):
        text = str(ref or "")
        if text.startswith("file:"):
            text = text[5:]
        if text.lower().endswith(".wav"):
            text = text[:-4]
        return text.lower()

    def _interval_form_state(self):
        return (
            self.interval_in_name.text().strip(),
            int(self.interval_in_minutes.value()),
            bool(self.interval_in_enabled.isChecked()),
            str(self.interval_cb_align.currentData() or "clock"),
            bool(self.interval_cb_allday.isChecked()),
            _time_to_minute(self.interval_time_start.time()),
            _time_to_minute(self.interval_time_end.time()),
            self._sound_key(self.interval_in_sound.currentData()),
            round(float(self.interval_in_volume.value()), 4),
            bool(self.interval_in_notify.isChecked()),
            bool(self.interval_in_topbar.isChecked()),
        )

    def _interval_rule_state(self, rule):
        if not isinstance(rule, dict):
            return None
        try:
            vol = float(rule.get("volume", 0.05))
            if vol > 1.0 and vol <= 10.0 and float(vol).is_integer():
                vol = vol / 10.0
        except (TypeError, ValueError):
            vol = 0.05
        return (
            str(rule.get("name") or "").strip(),
            int(rule.get("minutes") or 60),
            bool(rule.get("enabled", True)),
            str(rule.get("align_mode") or "clock"),
            bool(rule.get("all_day", True)),
            int(rule.get("start_minute") or 0),
            int(rule.get("end_minute") or 0),
            self._sound_key(rule.get("sound")),
            round(max(0.0, min(1.0, vol)), 4),
            bool(rule.get("show_notification", False)),
            bool(rule.get("show_in_top_bar", False)),
        )

    def _interval_is_dirty(self):
        if self._interval_cur is None or self._interval_loaded_state is None:
            return False
        return self._interval_form_state() != self._interval_loaded_state

    def _interval_refresh_dirty_indicator(self):
        dirty = self._interval_is_dirty()
        self.interval_lbl_dirty.setText(tr("● Unsaved changes", self.lang) if dirty else "")
        if hasattr(self, "interval_btn_revert"):
            self.interval_btn_revert.setEnabled(dirty)
        if hasattr(self, "interval_btn_save"):
            self.interval_btn_save.setEnabled(self._interval_cur is not None)

    def _interval_on_form_changed(self, *_args):
        if getattr(self, "_interval_loading_form", False):
            return
        self._interval_refresh_dirty_indicator()

    def _interval_wire_dirty_tracking(self):
        signals = (
            (self.interval_in_name.textChanged, self._interval_on_form_changed),
            (self.interval_in_minutes.valueChanged, self._interval_on_form_changed),
            (self.interval_in_enabled.toggled, self._interval_on_form_changed),
            (self.interval_cb_align.currentIndexChanged, self._interval_on_form_changed),
            (self.interval_cb_allday.toggled, self._interval_on_form_changed),
            (self.interval_time_start.timeChanged, self._interval_on_form_changed),
            (self.interval_time_end.timeChanged, self._interval_on_form_changed),
            (self.interval_in_sound.currentIndexChanged, self._interval_on_form_changed),
            (self.interval_in_volume.valueChanged, self._interval_on_form_changed),
            (self.interval_in_notify.toggled, self._interval_on_form_changed),
            (self.interval_in_topbar.toggled, self._interval_on_form_changed),
        )
        for signal, slot in signals:
            try:
                signal.connect(slot)
            except Exception:
                pass

    # ---- unsaved-change protection -----------------------------------
    def _interval_ask_unsaved(self):
        """Return 'save', 'discard' or 'cancel'. Overridable for tests."""
        handler = getattr(self, "_interval_prompt_handler", None)
        if callable(handler):
            return handler()
        if not self.isVisible():
            # Headless/programmatic callers cannot answer a modal box; the
            # documented programmatic contract is "keep the form as staged".
            return "cancel"
        box = QMessageBox(self)
        box.setWindowTitle(tr("Unsaved changes", self.lang))
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(tr(
            "The selected reminder has unsaved changes.\n"
            "Save them before switching to another reminder?", self.lang))
        save_btn = box.addButton(tr("Save", self.lang), QMessageBox.ButtonRole.AcceptRole)
        discard_btn = box.addButton(tr("Discard", self.lang), QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(tr("Cancel", self.lang), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save_btn:
            return "save"
        if clicked is discard_btn:
            return "discard"
        return "cancel"

    def _interval_confirm_replace_all(self, what):
        handler = getattr(self, "_interval_confirm_handler", None)
        if callable(handler):
            return bool(handler(what))
        if not self.isVisible():
            # Headless/programmatic caller: no operator to confirm with.
            return True
        box = QMessageBox(self)
        box.setWindowTitle(tr("Replace all reminders?", self.lang))
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(tr(
            "This replaces the WHOLE reminder collection with {}.\n"
            "Custom reminders will be removed. Continue?", self.lang).format(what))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _interval_confirm_leave_current(self):
        """True when it is safe to leave the current form.

        Interactive dialogs prompt; headless/programmatic callers (tests,
        automation) proceed deterministically and keep their staged values.
        """
        if not self._interval_is_dirty():
            return True
        if not callable(getattr(self, "_interval_prompt_handler", None)) and not self.isVisible():
            # Headless automation without an injected handler: proceed
            # deterministically and keep the staged values.
            return True
        choice = self._interval_ask_unsaved()
        if choice == "save":
            return bool(self._interval_save())
        if choice == "discard":
            self._interval_revert()
            return True
        return False

    # ---- list / selection --------------------------------------------
    @staticmethod
    def _interval_item_rule_id(item):
        if item is None:
            return None
        rid = item.data(0, Qt.ItemDataRole.UserRole)
        return rid if isinstance(rid, str) and rid else None

    def _interval_rule_summary(self, rule):
        enabled = tr("Yes", self.lang) if rule.get("enabled") else tr("No", self.lang)
        name = str(rule.get("name") or tr("Reminder", self.lang))
        if rule.get("all_day", True):
            hours = tr("All day", self.lang)
        else:
            start = _minute_to_time(rule.get("start_minute", 0)).toString("HH:mm")
            end = _minute_to_time(rule.get("end_minute", 1439)).toString("HH:mm")
            hours = f"{start}-{end}"
        mins = int(rule.get("minutes") or 60)
        every = f"{mins // 60} h" if mins % 60 == 0 else f"{mins} min"
        ref = rule.get("sound")
        sound = str(ref or "")
        if sound.startswith("file:"):
            sound = sound[5:]
        if sound.lower().endswith(".wav"):
            sound = sound[:-4]
        return enabled, name, hours, every, sound

    def _interval_ensure_unique_ids(self, rules):
        """Repair missing/malformed/duplicate ids IN PLACE (never drop rules).

        The production healer collapses duplicate ids before the dialog sees
        them, but a simplified backend (or a legacy profile written by an old
        build) can still hand us collisions. Two distinct reminders must stay
        distinct: the later one gets a fresh id and keeps all its data.
        """
        import uuid

        seen = set()
        changed = False
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            rid = rule.get("id")
            if not isinstance(rid, str) or not rid or rid in seen:
                rid = "interval_" + uuid.uuid4().hex[:8]
                while rid in seen:
                    rid = "interval_" + uuid.uuid4().hex[:8]
                rule["id"] = rid
                changed = True
            seen.add(rid)
        if changed:
            self._interval_mark_dirty()
        return rules

    def _interval_reload(self, select_id=None, *, reload_form=True):
        """Rebuild the list from stored data and load the selected rule.

        ``reload_form=False`` repaints the rows and re-selects the target but
        leaves the form exactly as staged; a caller that persists one field in
        isolation (the quick enable toggle) uses it so its own contract --
        only that field changes -- is not undone by a full form refill.
        """
        target = select_id if select_id is not None else self._interval_cur
        target_item = None
        self._interval_reloading = True
        self._suppress_interval_preview = True
        try:
            self.interval_list.blockSignals(True)
            self.interval_list.clear()
            rules = self._interval_ensure_unique_ids(self._interval_data_list())
            for rule in rules:
                if not isinstance(rule, dict):
                    continue
                rid = rule.get("id")
                if not isinstance(rid, str) or not rid:
                    continue
                item = QTreeWidgetItem(list(self._interval_rule_summary(rule)))
                item.setData(0, Qt.ItemDataRole.UserRole, rid)
                item.setToolTip(1, tr(
                    "Higher reminders take priority when schedules overlap.",
                    self.lang))
                from PyQt6.QtGui import QColor
                gold = QColor(217, 179, 64)
                dim = QColor(140, 140, 140)
                colour = gold if rule.get("enabled") else dim
                for col in range(5):
                    item.setForeground(col, colour)
                self.interval_list.addTopLevelItem(item)
                if rid == target:
                    target_item = item
            if target_item is None and self.interval_list.topLevelItemCount():
                target_item = self.interval_list.topLevelItem(0)
            if target_item is not None:
                self.interval_list.setCurrentItem(target_item)
        finally:
            self.interval_list.blockSignals(False)
            self._interval_reloading = False
            self._suppress_interval_preview = False
        if target_item is not None:
            if reload_form:
                self._interval_load(target_item)
            else:
                # The selection is already the target and the caller owns the
                # staged form; only the dirty indicator can have changed.
                self._interval_refresh_dirty_indicator()
        else:
            self._interval_clear_form()

    def _interval_select_rule(self, rule_id):
        """Programmatically select a row without re-entering the prompt."""
        if not isinstance(rule_id, str) or not rule_id:
            return None
        for i in range(self.interval_list.topLevelItemCount()):
            item = self.interval_list.topLevelItem(i)
            if self._interval_item_rule_id(item) == rule_id:
                self._interval_reloading = True
                try:
                    self.interval_list.blockSignals(True)
                    self.interval_list.setCurrentItem(item)
                finally:
                    self.interval_list.blockSignals(False)
                    self._interval_reloading = False
                return item
        return None

    def _interval_on_item_double_clicked(self, item, *_args):
        # A double click is two gestures, and the switch (with its
        # unsaved-change prompt) belongs to `currentItemChanged`; reloading the
        # row here would replay the load and discard a staged form on the row
        # that was already current.  Only focus the name field when this row
        # really is the loaded one.
        if self._interval_item_rule_id(item) != self._interval_cur:
            return
        self.interval_in_name.setFocus()
        self.interval_in_name.selectAll()

    def _interval_on_current_changed(self, cur, prev):
        if getattr(self, "_interval_reloading", False) or cur is None:
            return
        # The target row's stable id is captured BEFORE the unsaved-change
        # prompt: choosing Save rebuilds the list, which destroys every
        # QTreeWidgetItem including this one.  Resolving the item object
        # afterwards raised "wrapped C/C++ object ... has been deleted" from
        # inside the currentItemChanged signal handler, and an exception in a
        # Qt slot has no Python frame to catch it, so it terminated the app.
        rid = self._interval_item_rule_id(cur)
        if rid is None or rid == self._interval_cur:
            return
        if not self._interval_confirm_leave_current():
            self._interval_select_rule(self._interval_cur)
            return
        item = self._interval_select_rule(rid)
        if item is None:
            # The rule vanished while the prompt was open; the rebuild already
            # reflects the authoritative list.
            return
        self._interval_load(item)

    def _interval_clear_form(self):
        self._interval_loading_form = True
        try:
            self._interval_cur = None
            self._interval_loaded_state = None
            self.interval_lbl_editing.setText(tr("Editing: (no reminder selected)", self.lang))
            self.interval_lbl_dirty.setText("")
            if hasattr(self, "interval_quick_toggle"):
                self.interval_quick_toggle.setChecked(False)
                self.interval_quick_toggle.setEnabled(False)
            if hasattr(self, "interval_btn_save"):
                self.interval_btn_save.setEnabled(False)
            if hasattr(self, "interval_btn_revert"):
                self.interval_btn_revert.setEnabled(False)
        finally:
            self._interval_loading_form = False

    def _interval_load(self, item):
        rid = self._interval_item_rule_id(item)
        if rid is None:
            return False
        rule = self._interval_find(rid)
        if rule is None:
            # Stale row (rule deleted underneath): refresh from the store.
            self._interval_reload(select_id=None)
            return False
        self._interval_loading_form = True
        self._suppress_interval_preview = True
        try:
            self._interval_cur = rid
            self._interval_cur_object_id = None  # object identity is NOT identity
            name = str(rule.get("name") or "")
            self.interval_in_name.setText(name)
            self.interval_lbl_editing.setText(
                tr("Editing: {}", self.lang).format(name or tr("Reminder", self.lang)))
            mins = int(rule.get("minutes") or 60)
            self.interval_in_minutes.setValue(mins)
            self.interval_in_enabled.setChecked(bool(rule.get("enabled", True)))
            align = str(rule.get("align_mode", "clock"))
            idx = self.interval_cb_align.findData(align)
            if idx >= 0:
                self.interval_cb_align.setCurrentIndex(idx)
            self.interval_cb_allday.setChecked(bool(rule.get("all_day", True)))
            self.interval_time_start.setTime(_minute_to_time(rule.get("start_minute", 0)))
            self.interval_time_end.setTime(_minute_to_time(rule.get("end_minute", 1439)))
            self._interval_set_sound(str(rule.get("sound") or "newday"))
            v = rule.get("volume", 0.05)
            try:
                fv = float(v)
                if fv > 1.0 and fv <= 10.0 and float(fv).is_integer():
                    fv = fv / 10.0
                v = max(0.0, min(1.0, fv))
            except (TypeError, ValueError):
                v = 0.05
            self.interval_in_volume.setValue(float(v))
            self.interval_in_notify.setChecked(bool(rule.get("show_notification", True)))
            self.interval_in_topbar.setChecked(bool(rule.get("show_in_top_bar", False)))
            self.interval_clock.set_interval(mins, align)
            if hasattr(self, "interval_quick_toggle"):
                self.interval_quick_toggle.setEnabled(True)
                self.interval_quick_toggle.blockSignals(True)
                self.interval_quick_toggle.setChecked(bool(rule.get("enabled", True)))
                self.interval_quick_toggle.blockSignals(False)
            self._interval_loaded_state = self._interval_form_state()
        finally:
            self._interval_loading_form = False
            self._suppress_interval_preview = False
        self._interval_refresh_dirty_indicator()
        return True

    def _interval_reorder(self, *args):
        """Drag = scheduler priority. Persist stable-id order, nothing else."""
        if getattr(self, "_interval_reordering", False):
            return
        self._interval_reordering = True
        try:
            ids = []
            for i in range(self.interval_list.topLevelItemCount()):
                rid = self._interval_item_rule_id(self.interval_list.topLevelItem(i))
                if rid is not None:
                    ids.append(rid)
            if ids:
                self._interval_apply_order(ids)
        except Exception:
            pass
        finally:
            self._interval_reordering = False

    # ---- individual operations ---------------------------------------
    def _interval_fields_from_form(self):
        name = self.interval_in_name.text().strip() or tr("Reminder", self.lang)
        return {
            "name": name,
            "minutes": int(self.interval_in_minutes.value()),
            "enabled": bool(self.interval_in_enabled.isChecked()),
            "align_mode": self.interval_cb_align.currentData() or "clock",
            "all_day": bool(self.interval_cb_allday.isChecked()),
            "start_minute": _time_to_minute(self.interval_time_start.time()),
            "end_minute": _time_to_minute(self.interval_time_end.time()),
            "sound": self.interval_in_sound.currentData() or "newday",
            "volume": float(self.interval_in_volume.value()),
            "show_notification": bool(self.interval_in_notify.isChecked()),
            "show_in_top_bar": bool(self.interval_in_topbar.isChecked()),
        }

    def _interval_save(self):
        rid = self._interval_cur
        if rid is None:
            item = self.interval_list.currentItem()
            rid = self._interval_item_rule_id(item)
        if rid is None:
            return False
        fields = self._interval_fields_from_form()
        if not self._interval_update(rid, fields):
            return False
        self._interval_cur = rid
        rule = self._interval_find(rid)
        self._interval_loaded_state = self._interval_rule_state(rule)
        self._interval_reload(select_id=rid)
        return True

    def _interval_revert(self):
        rid = self._interval_cur
        if rid is None:
            return False
        rule = self._interval_find(rid)
        if rule is None:
            return False
        item = self._interval_select_rule(rid) or self.interval_list.currentItem()
        self._interval_load(item)
        self._interval_loaded_state = self._interval_rule_state(rule)
        self._interval_refresh_dirty_indicator()
        return True

    def _interval_toggle_selected_enabled(self):
        """Persist ONLY the enabled flag of the selected rule."""
        rid = self._interval_cur
        if rid is None:
            return False
        enabled = bool(self.interval_quick_toggle.isChecked())
        if not self._interval_update(rid, {"enabled": enabled}):
            return False
        # Keep the form in sync only for this field; other staged edits stay.
        self._interval_loading_form = True
        try:
            self.interval_in_enabled.setChecked(enabled)
        finally:
            self._interval_loading_form = False
        if self._interval_loaded_state is not None:
            state = list(self._interval_loaded_state)
            state[2] = enabled
            self._interval_loaded_state = tuple(state)
        # Repaint the row's enabled marker but do NOT reload the form: this
        # action's contract is that every other staged edit survives.
        self._interval_reload(select_id=rid, reload_form=False)
        return True

    def _interval_new(self):
        if not self._interval_confirm_leave_current():
            return None
        fields = self._interval_fields_from_form()
        name = self.interval_in_name.text().strip() or tr("Reminder", self.lang)
        fields["name"] = name
        fields["last_fired"] = 0.0
        fields["last_fired_minute"] = ""
        rid = self._interval_add(fields)
        if not rid:
            return None
        self._interval_cur = rid
        self._interval_reload(select_id=rid)
        return rid

    def _interval_delete(self):
        rid = self._interval_cur
        if rid is None:
            rid = self._interval_item_rule_id(self.interval_list.currentItem())
        if rid is None:
            return False
        if not self._interval_delete_rule(rid):
            return False
        self._interval_cur = None
        self._interval_loaded_state = None
        self._interval_reload(select_id=None)
        return True

    def _interval_preset_source(self, rule):
        """Canonical preset that originally produced ``rule``, if any."""
        if not isinstance(rule, dict):
            return None
        rid = rule.get("id")
        for preset in DEFAULT_INTERVAL_RULES:
            if preset.get("id") == rid:
                return preset
        name = str(rule.get("name") or "").strip()
        for preset in DEFAULT_INTERVAL_RULES:
            if name and str(preset.get("name") or "").strip() == name:
                return preset
        return None

    def _interval_reset_selected(self):
        rid = self._interval_cur
        if rid is None:
            return False
        rule = self._interval_find(rid)
        preset = self._interval_preset_source(rule)
        if preset is None:
            box = QMessageBox(self)
            box.setWindowTitle(tr("No preset available", self.lang))
            box.setIcon(QMessageBox.Icon.Information)
            box.setText(tr(
                "This reminder has no canonical preset, so there are no "
                "original values to restore. Use Revert to discard unsaved "
                "edits, or edit the fields directly.", self.lang))
            box.exec()
            return False
        fields = {k: preset[k] for k in self._interval_fields_from_form() if k in preset}
        if not self._interval_update(rid, fields):
            return False
        self._interval_reload(select_id=rid)
        return True

    def _interval_reset_defaults(self):
        import copy
        rules = self._interval_rules()
        if rules and not self._interval_confirm_replace_all(
                tr("the default 24h Chime preset", self.lang)):
            return False
        if not self._interval_confirm_leave_current():
            return False
        # Keep the previous collection recoverable until the dialog closes.
        self._interval_reset_backup = copy.deepcopy(list(rules))
        data = getattr(self.main_win, "data", None)
        if isinstance(data, dict):
            data["interval_notifs"] = copy.deepcopy(DEFAULT_INTERVAL_RULES)
        self._interval_cur = None
        self._interval_loaded_state = None
        if hasattr(self.main_win, "mark_dirty"):
            self._interval_mark_dirty()
        self._interval_reload()
        return True

    def _interval_restore_backup(self):
        """Recover the collection replaced by the last Reset All."""
        backup = getattr(self, "_interval_reset_backup", None)
        if not isinstance(backup, list):
            return False
        import copy
        data = getattr(self.main_win, "data", None)
        if isinstance(data, dict):
            data["interval_notifs"] = copy.deepcopy(backup)
            if hasattr(self.main_win, "mark_dirty"):
                self._interval_mark_dirty()
            self._interval_cur = None
            self._interval_loaded_state = None
            self._interval_reload()
            return True
        return False

    def _interval_preset_definitions(self):
        return {
            "chime": (tr("24h Chime (Genie / NewDay / Owl @ 0.05)", self.lang),
                      list(DAYPART_CHIME_RULES)),
            "workday": (tr("Workday Hours (09:00 - 18:00 @ 0.05)", self.lang), [{
                "id": "interval_workday",
                "name": tr("Workday (09:00 - 18:00)", self.lang),
                "minutes": 60,
                "enabled": True,
                "sound": "file:newday.wav",
                "volume": 0.05,
                "show_notification": True,
                "show_in_top_bar": False,
                "align_mode": "clock",
                "all_day": False,
                "start_minute": 540,
                "end_minute": 1079,
            }]),
            "hourly": (tr("Hourly Bell (24/7 @ 0.05)", self.lang), [{
                "id": "interval_hourly",
                "name": tr("Hourly Bell (24/7)", self.lang),
                "minutes": 60,
                "enabled": True,
                "sound": "file:newday.wav",
                "volume": 0.05,
                "show_notification": True,
                "show_in_top_bar": False,
                "align_mode": "clock",
                "all_day": True,
                "start_minute": 0,
                "end_minute": 1439,
            }]),
            "pomo": (tr("Pomodoro Focus (Every 25m @ 0.05)", self.lang), [{
                "id": "interval_pomo",
                "name": tr("Pomodoro Focus (25m)", self.lang),
                "minutes": 25,
                "enabled": True,
                "sound": "file:timer_tick_pack.wav",
                "volume": 0.05,
                "show_notification": True,
                "show_in_top_bar": True,
                "align_mode": "elapsed",
                "all_day": True,
                "start_minute": 0,
                "end_minute": 1439,
            }]),
            "night": (tr("Night Owl (22:00 - 06:00 @ 0.05)", self.lang), [{
                "id": "interval_night",
                "name": tr("Night Owl (22:00 - 06:00)", self.lang),
                "minutes": 60,
                "enabled": True,
                "sound": "file:menu1.wav",
                "volume": 0.05,
                "show_notification": True,
                "show_in_top_bar": False,
                "align_mode": "clock",
                "all_day": False,
                "start_minute": 1320,
                "end_minute": 419,
            }]),
        }

    def _interval_preset_store(self):
        """The one durable preset store for this dialog's host process.

        Bound to ``main_win`` so a test double can inject its own directory,
        and cached there rather than rebuilt per menu open (each build lists
        the data directory, and this menu opens on a click).
        """
        store = getattr(self.main_win, "_interval_preset_store", None)
        if store is None:
            store = IntervalPresetStore()
            try:
                setattr(self.main_win, "_interval_preset_store", store)
            except (AttributeError, TypeError):
                pass
        # SRC-138/R05: an interrupted batch that could not be finished means
        # the catalog is a mixture of two generations. Reading it silently
        # would present that mixture as the user's library, so the state is
        # reported once per dialog instead. The headline reuses an existing
        # translated key; the sentence after it is the store's own diagnostic,
        # which is English by construction and is never shown as a headline.
        problem = getattr(store, "recovery_problem", None)
        if problem and not getattr(self, "_interval_preset_recovery_reported",
                                   False):
            self._interval_preset_recovery_reported = True
            self._interval_preset_report_error(
                tr("Could not update this preset.", self.lang)
                + "\n\n" + problem)
        return store

    def _interval_show_presets_menu(self):
        import copy

        from PyQt6.QtCore import QPoint
        from PyQt6.QtWidgets import QMenu
        presets = self._interval_preset_definitions()
        menu = QMenu(self)
        add_menu = menu.addMenu(tr("Add preset reminder…", self.lang))
        replace_menu = menu.addMenu(tr("Replace all with preset…", self.lang))
        for key, (label, _rules) in presets.items():
            add_menu.addAction(label).setData(("add", key))
            replace_menu.addAction(label).setData(("replace", key))

        # My Presets: the durable library the user saved through this dialog.
        # A store read failure degrades to an empty section -- a broken data
        # directory must not take the whole presets menu down with it.
        try:
            user_presets = self._interval_preset_store().load()
        except Exception:
            user_presets = []
        if user_presets:
            menu.addSeparator()
            menu.addSection(tr("My Presets", self.lang))
            mine_add = menu.addMenu(tr("Add my preset…", self.lang))
            mine_replace = menu.addMenu(tr("Replace all with my preset…", self.lang))
            for preset in user_presets:
                pid = preset["id"]
                mine_add.addAction(preset["name"]).setData(("add_user", pid))
                mine_replace.addAction(preset["name"]).setData(
                    ("replace_user", pid))

        menu.addSeparator()
        save_act = menu.addAction(tr("Save current rules as preset…", self.lang))
        save_act.setData(("save_current", None))
        rename_act = menu.addAction(tr("Rename a preset…", self.lang))
        rename_act.setEnabled(bool(user_presets))
        rename_act.setData(("rename", None))
        dup_act = menu.addAction(tr("Duplicate a preset…", self.lang))
        dup_act.setEnabled(bool(user_presets))
        dup_act.setData(("duplicate", None))
        del_act = menu.addAction(tr("Delete a preset…", self.lang))
        del_act.setEnabled(bool(user_presets))
        del_act.setData(("delete", None))
        menu.addSeparator()
        undo = menu.addAction(tr("Restore configuration before last reset", self.lang))
        undo.setEnabled(isinstance(getattr(self, "_interval_reset_backup", None), list))
        undo.setData(("undo", None))

        pos = self.interval_btn_presets.mapToGlobal(QPoint(0, self.interval_btn_presets.height()))
        act = menu.exec(pos)
        if not act:
            return
        data = act.data()
        if not isinstance(data, tuple) or len(data) != 2:
            return
        mode, key = data
        if mode == "undo":
            self._interval_restore_backup()
            return
        if mode == "save_current":
            self._interval_preset_save_current()
            return
        if mode in ("rename", "duplicate", "delete"):
            self._interval_preset_manage(mode)
            return
        if mode in ("add_user", "replace_user"):
            self._interval_apply_user_preset(mode, key)
            return
        preset = presets.get(key)
        if preset is None:
            return
        label, rules = preset
        if mode == "add":
            if not self._interval_confirm_leave_current():
                return
            new_ids = []
            for rule in rules:
                payload = copy.deepcopy(rule)
                payload["id"] = None  # let the store mint a unique id
                new_ids.append(self._interval_add(payload))
            self._interval_cur = new_ids[-1] if new_ids else None
            self._interval_reload(select_id=self._interval_cur)
            return
        if not self._interval_confirm_replace_all(label):
            return
        if not self._interval_confirm_leave_current():
            return
        self._interval_reset_backup = copy.deepcopy(list(self._interval_rules()))
        data_obj = getattr(self.main_win, "data", None)
        if isinstance(data_obj, dict):
            data_obj["interval_notifs"] = copy.deepcopy(rules)
        self._interval_cur = None
        self._interval_loaded_state = None
        if hasattr(self.main_win, "mark_dirty"):
            self._interval_mark_dirty()
        self._interval_reload()

    # ------------------------------------------------------------------
    # My Presets: durable library management (T-1517)
    def _interval_apply_user_preset(self, mode, preset_id):
        """Apply one stored preset as Add or Replace all."""
        import copy

        try:
            preset = self._interval_preset_store().get(preset_id)
        except Exception:
            preset = None
        if preset is None:
            return
        rules = preset["rules"]
        label = preset["name"]
        if mode == "add_user":
            if not self._interval_confirm_leave_current():
                return
            new_ids = []
            for rule in rules:
                payload = copy.deepcopy(rule)
                payload["id"] = None  # let the rule store mint a unique id
                new_ids.append(self._interval_add(payload))
            self._interval_cur = new_ids[-1] if new_ids else None
            self._interval_reload(select_id=self._interval_cur)
            return
        if not self._interval_confirm_replace_all(label):
            return
        if not self._interval_confirm_leave_current():
            return
        self._interval_reset_backup = copy.deepcopy(list(self._interval_rules()))
        data_obj = getattr(self.main_win, "data", None)
        if isinstance(data_obj, dict):
            data_obj["interval_notifs"] = copy.deepcopy(rules)
        self._interval_cur = None
        self._interval_loaded_state = None
        if hasattr(self.main_win, "mark_dirty"):
            self._interval_mark_dirty()
        self._interval_reload()

    def _interval_preset_store_snapshot(self):
        """The current live rules, stripped to a preset-safe shape.

        Runtime history (``last_fired``) is dropped here as well as in the
        store: the dialog owns the shape it hands over, and a failed store
        write must not be the thing that discovers a live runtime field.
        """
        import copy

        rules = []
        for rule in self._interval_rules():
            if not isinstance(rule, dict):
                continue
            clean = copy.deepcopy(rule)
            clean.pop("last_fired", None)
            clean.pop("last_fired_minute", None)
            rules.append(clean)
        return rules

    def _interval_preset_save_current(self):
        from PyQt6.QtWidgets import QInputDialog

        rules = self._interval_preset_store_snapshot()
        if not rules:
            return
        name, ok = QInputDialog.getText(
            self, tr("Save preset", self.lang),
            tr("Preset name:", self.lang))
        if not ok or not name.strip():
            return
        self._interval_preset_save_named(name.strip())

    def _interval_preset_save_named(self, name):
        """Persist the current rules under ``name``; returns the stored doc.

        The prompt and the save are separate so the durable behaviour is
        exercised without a modal dialog blocking a headless test.
        """
        rules = self._interval_preset_store_snapshot()
        if not rules:
            return None
        kind = KIND_SINGLE if len(rules) == 1 else KIND_COLLECTION
        try:
            stored = self._interval_preset_store().create_preset(
                name, rules, kind)
        except PresetValidationError:
            # A name the store refuses is reported, never silently dropped.
            self._interval_preset_report_error(
                tr("Could not save this preset.", self.lang))
            return None
        # The preset library changed, not the live rules: repaint without
        # refilling the form, or the operator's staged edits vanish here.
        self._interval_reload(reload_form=False)
        return stored

    def _interval_preset_pick(self, title):
        """Ask which stored preset an action applies to; None on cancel."""
        from PyQt6.QtWidgets import QInputDialog

        try:
            presets = self._interval_preset_store().load()
        except Exception:
            presets = []
        if not presets:
            return None
        names = [p["name"] for p in presets]
        name, ok = QInputDialog.getItem(
            self, title, tr("Preset:", self.lang), names, 0, False)
        if not ok:
            return None
        for preset in presets:
            if preset["name"] == name:
                return preset
        return None

    def _interval_preset_manage(self, mode):
        from PyQt6.QtWidgets import QInputDialog, QMessageBox

        preset = self._interval_preset_pick(
            tr("Rename preset", self.lang) if mode == "rename"
            else tr("Duplicate preset", self.lang) if mode == "duplicate"
            else tr("Delete preset", self.lang))
        if preset is None:
            return
        store = self._interval_preset_store()
        try:
            if mode == "rename":
                new_name, ok = QInputDialog.getText(
                    self, tr("Rename preset", self.lang),
                    tr("New name:", self.lang), text=preset["name"])
                if ok and new_name.strip():
                    store.rename_preset(preset["id"], new_name.strip())
            elif mode == "duplicate":
                store.duplicate_preset(preset["id"])
            else:
                box = QMessageBox(self)
                box.setWindowTitle(tr("Delete preset", self.lang))
                box.setIcon(QMessageBox.Icon.Question)
                box.setText(tr("Delete {}?", self.lang).format(preset["name"]))
                box.setStandardButtons(
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if box.exec() == QMessageBox.StandardButton.Yes:
                    store.delete_preset(preset["id"])
        except (PresetValidationError, PresetNotFoundError):
            self._interval_preset_report_error(
                tr("Could not update this preset.", self.lang))
            return
        # Preset-library management never touches the live rules; keep the
        # operator's staged form edits intact.
        self._interval_reload(reload_form=False)

    def _interval_preset_report_error(self, message):
        from PyQt6.QtWidgets import QMessageBox

        box = QMessageBox(self)
        box.setWindowTitle(tr("Presets", self.lang))
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(message)
        box.exec()
