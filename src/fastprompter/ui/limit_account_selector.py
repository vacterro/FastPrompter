"""Settings control for choosing which discovered quota accounts are drawn."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from fastprompter.core.translations import tr


def hidden_account_keys(data: dict) -> set[str]:
    """Return persisted hidden keys, tolerating pre-codec/string profiles."""
    raw = data.get("limit_gauges_hidden_accounts", [])
    if isinstance(raw, (list, tuple, set)):
        return {str(key) for key in raw if key}
    return set()


def account_order(data: dict) -> list[str]:
    """Persisted draw order as a list of stable account keys."""
    raw = (data or {}).get("limit_gauges_account_order", [])
    if not isinstance(raw, (list, tuple)):
        return []
    seen = set()
    order = []
    for key in raw:
        key = str(key)
        if key and key not in seen:
            seen.add(key)
            order.append(key)
    return order


def ordered_accounts(accounts, data: dict | None = None):
    """Accounts in the user's draw order, unranked ones keeping discovery order.

    A key the order list does not mention is NOT dropped: it is appended after
    the ranked accounts. An allow-list here would make a newly discovered
    account invisible until the user happened to open the settings dialog.
    """
    ranked = account_order(data or {})
    if not ranked:
        return list(accounts)
    position = {key: index for index, key in enumerate(ranked)}
    tail = len(position)
    return sorted(
        accounts,
        key=lambda a: (position.get(a.key, tail),))


def visible_quota_accounts(data: dict, service, hide_unusable: bool):
    """The ONE account-visibility policy shared by the gauges and the overview.

    CORE-004: both views carried their own copy of this loop, so the two could
    drift apart. The rules, in order:

    * an explicitly hidden key is excluded;
    * an account whose provider authoritatively reports no active
      subscription/plan (:func:`account_has_no_subscription`) is omitted from
      the quota marks: there is no plan quota to meter. It remains listed and
      annotated in the account selector, the account-management surface;
    * any other account whose snapshot is missing or not OK/STALE (unprobed,
      ERROR, UNAVAILABLE, AUTH_REQUIRED) stays VISIBLE under both filters -- it
      is the diagnostic surface that keeps an auth failure, backoff or timeout
      discoverable instead of silently concealed (T-1243, and CORE-004's own
      repair clause 4). Neither filter applies: the filters answer "does this
      account have quota", and an unprobed account has no answer. Its state is
      reported separately by the gauge's "!" marker and each view's
      per-account note row;
    * hide-zero drops an account with no usable capacity
      (:func:`account_has_usage`, which also keeps a positive wallet);
    * available-only drops an account that cannot work right now
      (:func:`account_usable_now`).

    The result is returned in the user's draw order.
    """
    from fastprompter.core.usage_limits.model import (
        OK,
        STALE,
        account_has_no_subscription,
        account_has_usage,
        account_usable_now,
    )

    hidden = hidden_account_keys(data)
    hide_zero = str(data.get("limit_gauges_hide_zero_usage", "False")) == "True"
    snap = service.state_copy
    shown = []
    for a in snap.accounts:
        if a.key in hidden:
            continue
        shot = snap.snapshots.get(a.key)
        if account_has_no_subscription(shot):
            continue
        if shot is None or shot.status not in (OK, STALE):
            shown.append(a)
            continue
        if hide_zero and not account_has_usage(shot):
            continue
        if hide_unusable and not account_usable_now(shot):
            continue
        shown.append(a)
    return ordered_accounts(shown, data)


def _setting_map(data: dict, key: str) -> dict[str, str]:
    raw = data.get(key, {})
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if k}


def default_account_label(account) -> str:
    """Detected compact label used until the user explicitly overrides it.

    A shared account already carries the badge the control plane assigned it,
    so that badge is the answer. Falling through to the rules below would mint
    an ordinal out of the display name ("CL1", "CL2") that no registry ever
    issued and that silently renumbers itself when the roster changes.
    """
    canonical = str((getattr(account, "metadata", None) or {}).get(
        "compact_label") or "").strip()
    if canonical:
        return canonical
    if account.provider_id == "claude":
        # Same rule as Codex below: the ordinal only appears once a second
        # account exists, so a single-account machine keeps the badge it has
        # always had and two accounts never share one indistinguishable "CL".
        suffix = account.display_name.removeprefix("Claude").strip()
        return f"CL{suffix}" if suffix else "CL"
    if account.provider_id == "antigravity":
        # Same rule as Claude and Codex below, and for the same reason: a
        # registry badge wins above, and a locally discovered account derives
        # its ordinal from its display name. A static "AG" was the one badge
        # that matched no registry entry — the control plane issues AG1, AG2,
        # AG3 — so the first Antigravity slot drew as "AG" while the second and
        # third drew as AG2 and AG3.
        suffix = account.display_name.removeprefix("Antigravity").strip()
        return f"AG{suffix}" if suffix else "AG"
    if account.provider_id == "zcode":
        return "ZC"
    if account.provider_id == "codex":
        suffix = account.display_name.removeprefix("Codex").strip()
        return f"C{suffix or '1'}"
    if account.provider_id == "freebuff":
        return "FB"
    return account.provider_id[:2].upper() or "AI"


def short_account_label(account, data: dict | None = None) -> str:
    """User badge (including an intentionally blank one), or detected label."""
    labels = _setting_map(data or {}, "limit_gauges_account_labels")
    if account.key in labels:
        return labels[account.key].strip()
    return default_account_label(account)


def account_display_name(account, data: dict | None = None) -> str:
    """User-facing alias for tooltips; identity remains the stable key."""
    names = _setting_map(data or {}, "limit_gauges_account_names")
    return names.get(account.key, "").strip() or account.display_name


class LimitAccountSelector(QWidget):
    """Dynamic checkbox grid backed by stable ``provider:stable_id`` keys."""

    def __init__(self, main_win, service):
        super().__init__(main_win)
        self.main_win = main_win
        self._service = service
        self._signature = None
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(8)
        self._grid.setVerticalSpacing(1)
        self.sync(force=True)

    def sync(self, force=False):
        from fastprompter.core.usage_limits.model import (
            account_has_no_subscription,
        )

        state = self._service.state_copy
        accounts = ordered_accounts(state.accounts, self.main_win.data)
        hidden = hidden_account_keys(self.main_win.data)
        snapshots = getattr(state, "snapshots", {}) or {}
        suppressed = {
            a.key for a in accounts
            if account_has_no_subscription(snapshots.get(a.key))
        }
        # Accounts proven to be the SAME provider account. Two configured slots
        # on one Google login are two execution contexts and ONE quota pool; the
        # row says so instead of letting the panel imply a second pool.
        #
        # This is an ANNOTATION, never the mechanism. The deduplication that
        # decides capacity lives in the service and is exercised there directly,
        # so a service without the accessor degrades to "no label to draw" —
        # never to "these accounts are shared", and never to a merge.
        report = getattr(self._service, "identity_report", None)
        shared = report().get("shared_with", {}) if callable(report) else {}
        names = {a.key: a.display_name for a in accounts}
        signature = tuple((a.key, a.display_name, a.source_path,
                           a.key in hidden, shared.get(a.key, ""),
                           a.key in suppressed)
                          for a in accounts)
        if not force and signature == self._signature:
            return
        self._signature = signature
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # hide() before unparenting: a VISIBLE child handed to
                # setParent(None) becomes a top-level window, and the show
                # event it already has queued then paints it over the app.
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        if not accounts:
            self._grid.addWidget(QLabel(tr('No AI accounts detected')), 0, 0)
            return
        name_map = _setting_map(
            self.main_win.data, "limit_gauges_account_names")
        label_map = _setting_map(
            self.main_win.data, "limit_gauges_account_labels")
        self._grid.addWidget(QLabel(tr('Show')), 0, 0)
        self._grid.addWidget(QLabel(tr('Detected')), 0, 1)
        self._grid.addWidget(QLabel(tr('Your name')), 0, 2)
        self._grid.addWidget(QLabel(tr('Header')), 0, 3)
        self._grid.addWidget(QLabel(tr('Order')), 0, 4, 1, 2)
        last = len(accounts) - 1
        for index, account in enumerate(accounts):
            row = index + 1
            cb = QCheckBox()
            cb.setChecked(account.key not in hidden)
            cb.setToolTip(f"{account.provider_id}: {account.source_path}")
            cb.toggled.connect(
                lambda checked, key=account.key: self._set_visible(key, checked)
            )
            self._grid.addWidget(cb, row, 0)

            detected = QLabel(account.display_name)
            # The name is the plane's or the operator's, not ours: a "<" or "&"
            # in it must not open rich text or become a mnemonic underline.
            detected.setTextFormat(Qt.TextFormat.PlainText)
            detected.setToolTip(account.source_path)
            peer_key = shared.get(account.key, "")
            if account.key in suppressed:
                # Suppressed from the quota surfaces, never erased from account
                # management: this row is where the operator sees it still
                # exists and why it has no gauge.
                detected.setText(
                    f"{account.display_name} — {tr('no active subscription')}")
                detected.setToolTip(tr(
                    "The provider reports no active subscription or plan "
                    "quota. This account stays out of the quota gauges and "
                    "overview; its diagnostics remain listed here."))
            elif peer_key:
                # A quiet marker, never an error. Both slots work; they simply
                # do not have two quotas between them.
                peer_name = names.get(peer_key, peer_key)
                detected.setText(
                    f"{account.display_name} — "
                    f"{tr('Same provider account as')} {peer_name}")
                detected.setToolTip(tr(
                    "Both slots are signed in to the same provider account, "
                    "so they share a single quota pool."))
            self._grid.addWidget(detected, row, 1)

            name_edit = QLineEdit()
            name_edit.setMaxLength(40)
            name_edit.setPlaceholderText(account.display_name)
            name_edit.setText(name_map.get(account.key, ""))
            name_edit.setToolTip(
                tr('Optional account name used in limit details and hover'))
            name_edit.textEdited.connect(
                lambda text, key=account.key: self._set_name(key, text))
            self._grid.addWidget(name_edit, row, 2)

            badge_edit = QLineEdit()
            badge_edit.setMaxLength(8)
            badge_edit.setMaximumWidth(48)
            badge_edit.setText(label_map.get(
                account.key, default_account_label(account)))
            badge_edit.setToolTip(
                tr('Short header badge. Leave empty for no badge on this account.'))
            badge_edit.textEdited.connect(
                lambda text, key=account.key: self._set_badge(key, text))
            self._grid.addWidget(badge_edit, row, 3)

            move_up = QPushButton(tr('▲'))
            move_up.setFixedWidth(22)
            move_up.setEnabled(index > 0)
            move_up.setToolTip(tr('Draw this account earlier in the header'))
            move_up.clicked.connect(
                lambda _checked=False, key=account.key: self._move(key, -1))
            self._grid.addWidget(move_up, row, 4)

            move_down = QPushButton(tr('▼'))
            move_down.setFixedWidth(22)
            move_down.setEnabled(index < last)
            move_down.setToolTip(tr('Draw this account later in the header'))
            move_down.clicked.connect(
                lambda _checked=False, key=account.key: self._move(key, 1))
            self._grid.addWidget(move_down, row, 5)

    def _move(self, key: str, delta: int):
        """Shift one account up/down in the persisted draw order.

        The order is rewritten from the CURRENT full account list, not from the
        stored list: a stored order predating a discovery has no slot for the
        new account, and swapping inside it would silently drop the newcomer to
        the end on the next save.
        """
        accounts = ordered_accounts(
            self._service.state_copy.accounts, self.main_win.data)
        keys = [a.key for a in accounts]
        if key not in keys:
            return
        index = keys.index(key)
        target = index + delta
        if not 0 <= target < len(keys):
            return
        keys[index], keys[target] = keys[target], keys[index]
        self.main_win.data["limit_gauges_account_order"] = keys
        self._changed()
        self.sync(force=True)
        update_status = getattr(self.main_win, "_update_limit_status", None)
        if callable(update_status):
            update_status()

    def _set_visible(self, key: str, visible: bool):
        hidden = hidden_account_keys(self.main_win.data)
        if visible:
            hidden.discard(key)
        else:
            hidden.add(key)
        self.main_win.data["limit_gauges_hidden_accounts"] = sorted(hidden)
        self.main_win.mark_dirty()
        gauges = getattr(self.main_win, "limit_gauges", None)
        if gauges is not None:
            gauges.refresh_view()
        update_status = getattr(self.main_win, "_update_limit_status", None)
        if callable(update_status):
            update_status()

    def _set_name(self, key: str, value: str):
        names = _setting_map(
            self.main_win.data, "limit_gauges_account_names")
        value = value.strip()
        if value:
            names[key] = value
        else:
            names.pop(key, None)
        self.main_win.data["limit_gauges_account_names"] = names
        self._changed()

    def _set_badge(self, key: str, value: str):
        labels = _setting_map(
            self.main_win.data, "limit_gauges_account_labels")
        # Keep an empty string: unlike an empty full name it is an explicit
        # per-account request to draw no header badge.
        labels[key] = value.strip()
        self.main_win.data["limit_gauges_account_labels"] = labels
        self._changed()

    def _changed(self):
        self.main_win.mark_dirty()
        gauges = getattr(self.main_win, "limit_gauges", None)
        if gauges is not None:
            gauges.refresh_view()
