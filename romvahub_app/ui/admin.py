"""Admin pages, inside the app (nothing opens the website): Users, Tokens, AI settings, Pipeline and Calendar.

Access per area: Remote and Upwork, each No access / User / Admin. The Super
Admin sets any level; a Remote Admin or an Upwork Admin gives or takes User in
their own area. Nobody changes their own access or the Super Admin's (the
server checks this too).
"""

from __future__ import annotations

from datetime import date, datetime

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QAction, QBrush, QColor, QGuiApplication, QTextCharFormat
from PySide6.QtWidgets import (
    QAbstractItemView, QCalendarWidget, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QLabel,
    QHBoxLayout, QHeaderView, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit,
    QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import tasks, theme
from ..state import AppState
from ..statuses import GROUP_STARTS, INTERVIEW_STATUSES, KIND, STATUSES
from .widgets import Card, Chip, button, icon_button, label, page_header

# (label, role) for the role picker.
ROLE_CHOICES = [("Admin", "admin"), ("User", "user")]
ROLE_CHIP = {"Super Admin": "interview", "Admin": "ready", "User": "applied"}
AI_PROVIDERS = [("openai", "OpenAI"), ("anthropic", "Anthropic (Claude)"), ("gemini", "Google Gemini"),
                ("deepseek", "DeepSeek")]


LEVEL_NAME = {"none": "No access", "user": "User", "admin": "Admin"}
LEVEL_CHIP = {"none": "draft", "user": "applied", "admin": "ready"}
AREAS = [("remote", "Remote"), ("upwork", "Upwork")]


def level_of(user: dict, area: str) -> str:
    """The account's level in an area ("none", "user", "admin"), also from an older server."""
    if user.get("superAdmin"):
        return "admin"
    value = user.get(area)
    if value in LEVEL_NAME:
        return value
    if area == "remote":
        return "admin" if user.get("role") == "admin" else "user"
    return "none"


def _session_level(session, area: str) -> str:
    return session.level(area)


def levels_for(session, user: dict | None, area: str) -> list[str]:
    """The levels this admin may set in `area` (the server checks the same). Empty: not theirs to change."""
    if session.is_super_admin:
        return [] if user and (user.get("superAdmin") or user.get("id") == (session.user or {}).get("id")) \
            else ["none", "user", "admin"]
    if _session_level(session, area) != "admin":
        return []
    if user and (user.get("superAdmin") or user.get("id") == (session.user or {}).get("id")
                 or level_of(user, area) == "admin"):
        return []
    return ["none", "user"]


def can_manage(session, user: dict) -> bool:
    """Email, password, status and delete: only an admin of every area the account is in."""
    if session.is_super_admin:
        return True
    if user.get("superAdmin"):
        return False
    return all(level_of(user, area) == "none" or _session_level(session, area) == "admin" for area, _n in AREAS)


def waiting(user: dict) -> bool:
    return not user.get("superAdmin") and all(level_of(user, a) == "none" for a, _n in AREAS)


def role_of(user: dict) -> str:
    """Super Admin, Admin or User."""
    if user.get("role") == "admin":
        return "Super Admin" if user.get("superAdmin") else "Admin"
    return "User"


def _message(error: Exception) -> str:
    return getattr(error, "message", str(error))


def _when(value: str | None, with_time: bool = True) -> str:
    if not value:
        return "—"
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo:
            moment = moment.astimezone()
        return moment.strftime("%b %d, %Y %H:%M" if with_time else "%b %d, %Y")
    except ValueError:
        return value


def _table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setShowGrid(False)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setWordWrap(False)
    table.verticalHeader().setDefaultSectionSize(48)
    hh = table.horizontalHeader()
    hh.setHighlightSections(False)
    hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    hh.setSectionResizeMode(QHeaderView.Stretch)
    return table


def _item(text: str, data=None, muted: bool = False) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setToolTip(text)
    if data is not None:
        item.setData(Qt.UserRole, data)
    if muted:
        item.setForeground(QBrush(QColor(theme.colors()["muted"])))
    return item


def _chip_cell(text: str, kind: str) -> QWidget:
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(6, 0, 0, 0)
    lay.addWidget(Chip(text, kind))
    lay.addStretch(1)
    return box


def _boxed(widget: QWidget) -> QFrame:
    card = QFrame()
    card.setObjectName("TableCard")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(1, 1, 1, 1)
    lay.addWidget(widget)
    return card


class _Page(QWidget):
    """Header with a Refresh button, an error line, and `reload()` on first show."""

    def __init__(self, state: AppState, title: str, subtitle: str):
        super().__init__()
        self.setObjectName("Page")
        self.state = state
        self._loaded_once = False
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(24, 20, 24, 16)
        self.lay.setSpacing(14)
        self.head = QHBoxLayout()
        self.head.setSpacing(8)
        self.head.addWidget(page_header(title, subtitle), 1)
        self.head.addWidget(icon_button("refresh", "Refresh", self.reload), 0, Qt.AlignTop)
        self.lay.addLayout(self.head)
        self.error = label("", "Error", wrap=True)
        self.error.hide()
        self.lay.addWidget(self.error)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._loaded_once:
            self._loaded_once = True
            self.reload()

    def reload(self) -> None:  # pragma: no cover - overridden
        pass

    def set_error(self, text: str) -> None:
        self.error.setText(text)
        self.error.setVisible(bool(text))

    def failed(self, error: Exception) -> None:
        self.state.report_error(error)
        self.set_error(_message(error))


def _dialog(parent: QWidget, title: str, width: int = 460) -> tuple[QDialog, QVBoxLayout]:
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setMinimumWidth(width)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(20, 18, 20, 16)
    lay.setSpacing(12)
    return dlg, lay


def _ok_cancel(dlg: QDialog, lay: QVBoxLayout, ok_text: str) -> QDialogButtonBox:
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.button(QDialogButtonBox.Ok).setText(ok_text)
    buttons.button(QDialogButtonBox.Ok).setObjectName("Primary")
    buttons.rejected.connect(dlg.reject)
    lay.addWidget(buttons)
    return buttons


# ============================================================================ Users
class UsersPage(_Page):
    HEADERS = ["Name", "Email", "Remote", "Upwork", "Status", "Applications", "Upwork jobs", "Last sign-in", "Where"]

    def __init__(self, state: AppState):
        super().__init__(state, "Users", "Sign-in accounts, and their access to Remote and Upwork. New sign-ups "
                                         "wait here (“Waiting”) until you give them access.")
        self.users: list[dict] = []
        self.head.addWidget(button("Add user", "Primary", self._add), 0, Qt.AlignTop)

        self.table = _table(self.HEADERS)
        self.table.doubleClicked.connect(lambda _i: self._edit())
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        self.table.itemSelectionChanged.connect(self._selection)
        self.lay.addWidget(_boxed(self.table), 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.edit_btn = button("Edit", "", self._edit)
        self.profiles_btn = button("Profiles…", "", self._profiles, "Which Profiles this user works on")
        self.history_btn = button("Sign-ins…", "", self._history)
        self.suspend_btn = button("Suspend", "", self._toggle_suspend)
        self.delete_btn = button("Delete", "", self._delete)
        # The Super Admin's switch on an admin: may they see, manage and use their users' API keys?
        self.keys_btn = button("Keys: off", "", self._toggle_keys,
                               "Can control users' API keys (off for every admin at first)")
        # Upwork (2026-12-21): a restricted Upwork User sees only their own finds, and no live updates from others.
        self.restrict_btn = button("Restrict: off", "", self._toggle_restrict,
                                   "Sees only their own finds on shared jobs; no live updates from other users")
        self.activity_btn = button("Activity…", "", self._activity,
                                   "Each Upwork user's searches, finds and credits")
        for btn in (self.edit_btn, self.profiles_btn, self.history_btn, self.suspend_btn, self.delete_btn,
                    self.keys_btn, self.restrict_btn, self.activity_btn):
            actions.addWidget(btn)
        # Only the Super Admin deletes accounts; an area admin suspends them instead.
        self.delete_btn.setVisible(state.session.is_super_admin)
        self.keys_btn.setVisible(state.session.is_super_admin)
        upwork_admin = state.session.is_super_admin or state.session.is_upwork_admin
        self.restrict_btn.setVisible(upwork_admin)
        self.activity_btn.setVisible(upwork_admin)
        actions.addStretch(1)
        self.count = label("", "Muted")
        actions.addWidget(self.count)
        self.lay.addLayout(actions)
        self._selection()

    # -------------------------------------------------------------- data
    def reload(self) -> None:
        self.set_error("")
        tasks.run(lambda: self.state.api.request("GET", "/api/admin/users"), self._show, self.failed, owner=self)

    def _show(self, users: list[dict]) -> None:
        keep = self._current_id()
        self.users = list(users or [])
        t = self.table
        t.setRowCount(len(self.users))
        for r, u in enumerate(self.users):
            suspended = u.get("status") == "suspended"
            t.setItem(r, 0, _item(u.get("displayName") or u.get("email", ""), u.get("id")))
            t.setItem(r, 1, _item(u.get("email", ""), muted=True))
            for col, (area, _name) in ((2, AREAS[0]), (3, AREAS[1])):
                lvl = level_of(u, area)
                text = "Super Admin" if u.get("superAdmin") else ("Waiting" if waiting(u) else LEVEL_NAME[lvl])
                t.setItem(r, col, _item(""))
                t.setCellWidget(r, col, _chip_cell(text, "interview" if waiting(u) else LEVEL_CHIP[lvl]))
            t.setItem(r, 4, _item(""))
            t.setCellWidget(r, 4, _chip_cell("Suspended" if suspended else "Active", "failed" if suspended else "draft"))
            t.setItem(r, 5, _item(str(u.get("bidCount", 0))))
            t.setItem(r, 6, _item(str(u.get("upworkJobCount", 0))))
            t.setItem(r, 7, _item(_when(u.get("lastLoginAt")), muted=True))
            t.setItem(r, 8, _item(u.get("lastLoginLocation") or u.get("lastLoginIp") or "—", muted=True))
            if u.get("id") == keep:
                t.selectRow(r)
        waiting_count = sum(1 for u in self.users if waiting(u))
        self.count.setText(f"{len(self.users)} accounts" + (f"  ·  {waiting_count} waiting for access"
                                                           if waiting_count else ""))
        self._selection()

    def _current_id(self) -> str | None:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        return item.data(Qt.UserRole) if item and self.table.selectionModel().hasSelection() else None

    def _current(self) -> dict | None:
        uid = self._current_id()
        return next((u for u in self.users if u.get("id") == uid), None)

    def _is_me(self, user: dict) -> bool:
        return user.get("id") == (self.state.session.user or {}).get("id")

    def _selection(self) -> None:
        user = self._current()
        session = self.state.session
        # The Super Admin's account is changed by the Super Admin only (the server says so too).
        locked = bool(user) and bool(user.get("superAdmin")) and not session.is_super_admin
        changeable = bool(user) and (can_manage(session, user)
                                     or any(levels_for(session, user, a) for a, _n in AREAS))
        self.edit_btn.setEnabled(changeable and not locked)
        self.edit_btn.setToolTip("Only the Super Admin can change this account." if locked else "")
        self.history_btn.setEnabled(bool(user))
        remote_user = bool(user) and level_of(user, "remote") == "user"
        self.profiles_btn.setEnabled(session.is_admin and remote_user)
        self.profiles_btn.setToolTip("Which Profiles this user works on" if remote_user
                                     else "Only for Remote Users (admins work on every Profile).")
        any_admin = bool(user) and any(level_of(user, a) == "admin" for a, _n in AREAS)
        plain = bool(user) and not any_admin and not self._is_me(user) and can_manage(session, user)
        self.suspend_btn.setEnabled(plain)
        self.delete_btn.setEnabled(plain and session.is_super_admin)
        self.suspend_btn.setText("Reactivate" if user and user.get("status") == "suspended" else "Suspend")
        tip = "" if plain or not user else "Admins can't be suspended or deleted. Make them a User first."
        self.suspend_btn.setToolTip(tip)
        self.delete_btn.setToolTip(tip)
        keys_admin = session.is_super_admin and any_admin and not bool(user.get("superAdmin"))
        self.keys_btn.setEnabled(keys_admin)
        on = bool(user) and bool(user.get("canControlKeys"))
        self.keys_btn.setText("Keys: on" if on and keys_admin else "Keys: off")
        self.keys_btn.setToolTip(
            ("Can control users' API keys: on. Click to turn off." if on else
             "Can control users' API keys: off. Click to turn on.") if keys_admin else
            "Only for an admin: may they see, manage and use their users' API keys.")
        upwork_user = bool(user) and level_of(user, "upwork") == "user" and not bool(user.get("superAdmin"))
        restricted = bool(user) and bool(user.get("restricted"))
        self.restrict_btn.setEnabled(upwork_user)
        self.restrict_btn.setText("Restrict: on" if restricted and upwork_user else "Restrict: off")
        self.restrict_btn.setToolTip(
            ("Restricted: sees only their own finds, no live updates from others. Click to turn off." if restricted else
             "Not restricted. Click to make them see only their own finds.") if upwork_user else
            "Only for an Upwork User.")

    def _menu(self, pos) -> None:
        if not self._current():
            return
        menu = QMenu(self)
        for btn in (self.edit_btn, self.profiles_btn, self.history_btn, self.suspend_btn, self.delete_btn,
                    self.keys_btn, self.restrict_btn, self.activity_btn):
            if not btn.isVisible():
                continue
            action = menu.addAction(btn.text(), btn.click)
            action.setEnabled(btn.isEnabled())
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _run(self, fn, message: str = "") -> None:
        def done(_r):
            self.reload()
            if message:
                self.state.mark_online()

        tasks.run(fn, done, lambda e: QMessageBox.warning(self, "Users", _message(e)), owner=self)

    # -------------------------------------------------------------- actions
    def _user_form(self, user: dict | None) -> None:
        new = user is None
        dlg, lay = _dialog(self, "Add user" if new else f"Edit {user.get('email', '')}")
        form = QFormLayout()
        form.setVerticalSpacing(10)
        email = QLineEdit("" if new else user.get("email", ""))
        form.addRow("Email", email)
        password = QLineEdit()
        password.setEchoMode(QLineEdit.Password)
        password.setPlaceholderText("At least 12 characters" if new else "Leave empty to keep the password")
        form.addRow("Password", password)
        session = self.state.session
        if not new and not can_manage(session, user):
            for field in (email, password):
                field.setEnabled(False)
                field.setToolTip("This account is also in an area you don't run: ask the Super Admin.")
        combos: dict[str, QComboBox] = {}
        for area, name in AREAS:
            combo = QComboBox()
            allowed = levels_for(session, user, area)
            if new:
                current = "user" if (area == "remote" and session.is_admin) or (
                    area == "upwork" and not session.is_admin and session.is_upwork_admin) else "none"
            else:
                current = level_of(user, area)
            for lvl in ("none", "user", "admin"):
                if lvl in allowed or lvl == current:
                    combo.addItem(LEVEL_NAME[lvl], lvl)
            combo.setCurrentIndex(max(0, combo.findData(current)))
            combo.setEnabled(bool(allowed))
            if not allowed:
                combo.setToolTip("You can't change this." if not new else f"Only a {name} Admin gives {name} access.")
            form.addRow(name, combo)
            combos[area] = combo
        lay.addLayout(form)
        lay.addWidget(label("Remote: applications, Profiles and Resumes. Upwork: the Upwork jobs saved with betaU. "
                            "Admin of an area: everything in it. Only the Super Admin makes admins.", "Muted",
                            wrap=True))
        buttons = _ok_cancel(dlg, lay, "Add user" if new else "Save")

        def accept():
            mail = email.text().strip()
            if not mail:
                QMessageBox.warning(dlg, "Users", "Enter the email.")
                return
            if (new or password.text()) and len(password.text()) < 12:
                QMessageBox.warning(dlg, "Users", "The password must be at least 12 characters.")
                return
            if new:
                body = {"email": mail, "password": password.text(),
                        "remote": combos["remote"].currentData(), "upwork": combos["upwork"].currentData()}
                self._run(lambda: self.state.api.request("POST", "/api/admin/users", json_body=body))
            else:
                body = {}
                if email.isEnabled() and mail != user.get("email"):
                    body["email"] = mail
                if password.isEnabled() and password.text():
                    body["password"] = password.text()
                for area, combo in combos.items():
                    if combo.isEnabled() and combo.currentData() != level_of(user, area):
                        body[area] = combo.currentData()
                if not body:
                    dlg.accept()
                    return
                uid = user["id"]
                self._run(lambda: self.state.api.request("PATCH", f"/api/admin/users/{uid}", json_body=body))
            dlg.accept()

        buttons.accepted.connect(accept)
        dlg.exec()

    def _add(self) -> None:
        self._user_form(None)

    def _edit(self) -> None:
        user = self._current()
        if user and self.edit_btn.isEnabled():
            self._user_form(user)

    def _toggle_suspend(self) -> None:
        user = self._current()
        if not user:
            return
        suspend = user.get("status") != "suspended"
        if suspend and QMessageBox.question(
                self, "Suspend", f"Suspend {user.get('email')}? They are signed out and can't sign in until "
                                 "you reactivate them.") != QMessageBox.Yes:
            return
        body = {"status": "suspended" if suspend else "active"}
        uid = user["id"]
        self._run(lambda: self.state.api.request("PATCH", f"/api/admin/users/{uid}", json_body=body))

    def _toggle_keys(self) -> None:
        user = self._current()
        if not user or not self.keys_btn.isEnabled():
            return
        body = {"canControlKeys": not bool(user.get("canControlKeys"))}
        uid = user["id"]
        self._run(lambda: self.state.api.request("PATCH", f"/api/admin/users/{uid}", json_body=body))

    def _toggle_restrict(self) -> None:
        user = self._current()
        if not user or not self.restrict_btn.isEnabled():
            return
        body = {"restricted": not bool(user.get("restricted"))}
        uid = user["id"]
        self._run(lambda: self.state.api.request("PATCH", f"/api/admin/users/{uid}", json_body=body))

    def _activity(self) -> None:
        _ActivityDialog(self, self.state).exec()

    def _delete(self) -> None:
        user = self._current()
        if not user or not self.state.session.is_super_admin:
            return
        text, ok = _confirm_text(self, "Delete user",
                                 f"This deletes {user.get('email')} and every application filed under the account. "
                                 "It can't be undone.\n\nType the email to confirm:")
        if not ok:
            return
        if text.strip().lower() != str(user.get("email", "")).lower():
            QMessageBox.information(self, "Delete user", "The email didn't match. Nothing was deleted.")
            return
        uid = user["id"]
        self._run(lambda: self.state.api.request("DELETE", f"/api/admin/users/{uid}"))

    def _profiles(self) -> None:
        user = self._current()
        if not user:
            return
        api, uid = self.state.api, user["id"]

        def fetch():
            return api.request("GET", "/api/admin/profiles"), api.request("GET", f"/api/admin/users/{uid}/shared-profiles")

        tasks.run(fetch, lambda r: self._profiles_dialog(user, *r),
                  lambda e: QMessageBox.warning(self, "Profiles", _message(e)), owner=self)

    def _profiles_dialog(self, user: dict, profiles: list[dict], shared) -> None:
        shared_ids = {p.get("id") if isinstance(p, dict) else p for p in (shared or [])}
        dlg, lay = _dialog(self, f"Profiles for {user.get('email', '')}")
        lay.addWidget(label("Tick the Profiles this user works on.", "Muted", wrap=True))
        box = QListWidget()
        for p in profiles or []:
            item = QListWidgetItem(p.get("displayName") or "Profile")
            item.setData(Qt.UserRole, p.get("id"))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if p.get("id") in shared_ids else Qt.Unchecked)
            box.addItem(item)
        lay.addWidget(box, 1)
        buttons = _ok_cancel(dlg, lay, "Save")

        def accept():
            ids = [box.item(i).data(Qt.UserRole) for i in range(box.count())
                   if box.item(i).checkState() == Qt.Checked]
            uid = user["id"]
            self._run(lambda: self.state.api.request("PUT", f"/api/admin/users/{uid}/shared-profiles",
                                                     json_body={"profileIds": ids}))
            dlg.accept()

        buttons.accepted.connect(accept)
        dlg.resize(460, 480)
        dlg.exec()

    def _history(self) -> None:
        user = self._current()
        if not user:
            return
        uid = user["id"]
        tasks.run(lambda: self.state.api.request("GET", f"/api/admin/users/{uid}/login-history"),
                  lambda rows: self._history_dialog(user, rows),
                  lambda e: QMessageBox.warning(self, "Sign-ins", _message(e)), owner=self)

    def _history_dialog(self, user: dict, rows: list[dict]) -> None:
        dlg, lay = _dialog(self, f"Sign-ins of {user.get('email', '')}", 820)
        table = _table(["When", "Where", "IP", "Browser", "System", "Network"])
        table.setRowCount(len(rows or []))
        for r, row in enumerate(rows or []):
            table.setItem(r, 0, _item(_when(row.get("createdAt"))))
            table.setItem(r, 1, _item(row.get("locationLabel") or "—"))
            table.setItem(r, 2, _item(row.get("ip") or "—"))
            table.setItem(r, 3, _item(row.get("browser") or "—"))
            table.setItem(r, 4, _item(" · ".join(x for x in (row.get("os"), row.get("deviceType")) if x) or "—"))
            table.setItem(r, 5, _item(row.get("isp") or row.get("org") or "—"))
        lay.addWidget(_boxed(table), 1)
        if not rows:
            lay.addWidget(label("No sign-ins yet.", "Muted"))
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(dlg.reject)
        lay.addWidget(close)
        dlg.resize(860, 480)
        dlg.exec()


_SERVICE_NAMES = {"hunter": "Hunter", "tavily": "Tavily", "prospeo": "Prospeo", "icypeas": "Icypeas",
                  "signalhire": "SignalHire", "contactout": "ContactOut", "chatgpt": "ChatGPT", "gemini": "Gemini", "claude": "Claude",
                  "deepseek": "DeepSeek", "grok": "Grok"}


class _ActivityDialog(QDialog):
    """The Upwork Activity page (2026-12-21): each user's searches, what they found, and the credits used."""

    PERIODS = [("Today", 1), ("Last 7 days", 7), ("Last 30 days", 30), ("Last 90 days", 90), ("All", 0)]

    def __init__(self, parent: QWidget, state: AppState):
        super().__init__(parent)
        self.state = state
        self.setWindowTitle("Upwork activity")
        self.setMinimumWidth(900)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        top = QHBoxLayout()
        self.note = label("", "Muted", wrap=True)
        top.addWidget(self.note, 1)
        self.period = QComboBox()
        for name, days in self.PERIODS:
            self.period.addItem(name, days)
        self.period.setCurrentIndex(2)
        self.period.currentIndexChanged.connect(lambda _i: self.reload())
        top.addWidget(self.period)
        lay.addLayout(top)
        self.table = _table(["User"])
        self.table.setSortingEnabled(True)
        lay.addWidget(_boxed(self.table), 1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        lay.addWidget(close)
        self.resize(1100, 560)
        self.reload()

    def reload(self) -> None:
        days = self.period.currentData()
        params = {"days": days} if days else None
        tasks.run(lambda: self.state.api.request("GET", "/api/upwork/activity", params=params), self._show,
                  lambda e: QMessageBox.warning(self, "Activity", _message(e)), owner=self)

    def _show(self, report: dict) -> None:
        services = list(report.get("services") or [])
        users = list(report.get("users") or [])
        since = report.get("since")
        self.note.setText("Find people and Find contact info: searches · how many found something. A service shows its "
                          "searches and the credits its keys used." + (f" Counted since {_when(since)}." if since else ""))
        headers = ["User", "Restricted", "Find people", "LinkedIn", "Find contact", "Emails", "Phones"] + [
            _SERVICE_NAMES.get(s, s) for s in services]
        t = self.table
        t.setSortingEnabled(False)
        t.clear()
        t.setColumnCount(len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setRowCount(len(users))

        def num(value, text: str | None = None) -> QTableWidgetItem:
            item = QTableWidgetItem()
            item.setData(Qt.DisplayRole, text if text is not None else value)
            item.setData(Qt.UserRole, value)
            return item

        def rate(found: int, total: int) -> str:
            return f"{total}  ·  {round(found * 100 / total)}%" if total else "0"

        for r, u in enumerate(users):
            t.setItem(r, 0, _item(u.get("name") or u.get("email", "")))
            t.setItem(r, 1, _item("Yes" if u.get("restricted") else ("—" if u.get("upwork") != "user" else "No"),
                                  muted=not u.get("restricted")))
            t.setItem(r, 2, _item(rate(u.get("peopleFound", 0), u.get("peopleSearches", 0))))
            t.setItem(r, 3, num(u.get("linkedins", 0)))
            t.setItem(r, 4, _item(rate(u.get("contactFound", 0), u.get("contactSearches", 0))))
            t.setItem(r, 5, num(u.get("emails", 0)))
            t.setItem(r, 6, num(u.get("phones", 0)))
            for c, key in enumerate(services, start=7):
                one = (u.get("services") or {}).get(key) or {}
                credits = one.get("credits")
                text = f"{one.get('searches', 0)}" + (f"  ·  {credits:g} credits" if credits else "")
                t.setItem(r, c, _item(text))
        t.setSortingEnabled(True)
        t.resizeColumnsToContents()


def _confirm_text(parent: QWidget, title: str, text: str) -> tuple[str, bool]:
    dlg, lay = _dialog(parent, title)
    lay.addWidget(label(text, "", wrap=True))
    edit = QLineEdit()
    lay.addWidget(edit)
    buttons = _ok_cancel(dlg, lay, "Delete")
    buttons.accepted.connect(dlg.accept)
    ok = dlg.exec() == QDialog.Accepted
    return edit.text(), ok


# ============================================================================ Tokens
class TokensPage(_Page):
    HEADERS = ["Profile", "Label", "Token", "Made by", "Made", "Last used", "Expires", "State"]

    def __init__(self, state: AppState):
        super().__init__(state, "Tokens", "Profile tokens for the app, the extension and the agent. One token opens "
                                          "one Profile. Only the Super Admin makes and revokes them.")
        self.rows: list[dict] = []
        self.new_btn = button("New token", "Primary", self._new)
        self.head.addWidget(self.new_btn, 0, Qt.AlignTop)
        self.table = _table(self.HEADERS)
        self.table.itemSelectionChanged.connect(self._selection)
        self.lay.addWidget(_boxed(self.table), 1)
        row = QHBoxLayout()
        self.revoke_btn = button("Revoke", "", self._revoke, "It stops working at once")
        row.addWidget(self.revoke_btn)
        row.addStretch(1)
        self.lay.addLayout(row)
        self._selection()
        if not state.session.is_super_admin:
            self.new_btn.setEnabled(False)
            self.set_error("Only the Super Admin can see, make and revoke tokens.")

    def reload(self) -> None:
        if not self.state.session.is_super_admin:
            return
        self.set_error("")
        tasks.run(lambda: self.state.api.request("GET", "/api/admin/tokens"), self._show, self.failed, owner=self)

    def _state(self, t: dict) -> tuple[str, str]:
        if t.get("revokedAt"):
            return "Revoked", "failed"
        exp = t.get("expiresAt")
        if exp:
            try:
                if datetime.fromisoformat(exp.replace("Z", "+00:00")) < datetime.now().astimezone():
                    return "Expired", "draft"
            except ValueError:
                pass
        return "Working", "offer"

    def _show(self, rows: list[dict]) -> None:
        self.rows = list(rows or [])
        t = self.table
        t.setRowCount(len(self.rows))
        for r, tok in enumerate(self.rows):
            text, kind = self._state(tok)
            t.setItem(r, 0, _item((tok.get("profile") or {}).get("name", ""), tok.get("id")))
            t.setItem(r, 1, _item(tok.get("label") or "—", muted=not tok.get("label")))
            t.setItem(r, 2, _item(f"{tok.get('prefix', 'rmv_')}…", muted=True))
            t.setItem(r, 3, _item(tok.get("createdBy") or "—", muted=True))
            t.setItem(r, 4, _item(_when(tok.get("createdAt"), False), muted=True))
            t.setItem(r, 5, _item(_when(tok.get("lastUsedAt")), muted=True))
            t.setItem(r, 6, _item(_when(tok.get("expiresAt"), False), muted=True))
            t.setItem(r, 7, _item(""))
            t.setCellWidget(r, 7, _chip_cell(text, kind))
        self._selection()

    def _current(self) -> dict | None:
        row = self.table.currentRow()
        if row < 0 or not self.table.selectionModel().hasSelection():
            return None
        tid = self.table.item(row, 0).data(Qt.UserRole)
        return next((t for t in self.rows if t.get("id") == tid), None)

    def _selection(self) -> None:
        tok = self._current()
        self.revoke_btn.setEnabled(bool(tok) and not tok.get("revokedAt"))

    def _new(self) -> None:
        tasks.run(lambda: self.state.api.request("GET", "/api/admin/profiles"), self._new_dialog,
                  lambda e: QMessageBox.warning(self, "Tokens", _message(e)), owner=self)

    def _new_dialog(self, profiles: list[dict]) -> None:
        dlg, lay = _dialog(self, "New token")
        form = QFormLayout()
        form.setVerticalSpacing(10)
        profile = QComboBox()
        for p in profiles or []:
            profile.addItem(p.get("displayName") or "Profile", p.get("id"))
        index = profile.findData(self.state.profile_id)
        if index >= 0:
            profile.setCurrentIndex(index)
        form.addRow("Profile", profile)
        name = QLineEdit()
        name.setPlaceholderText("Who or what it is for (e.g. a user's name)")
        form.addRow("Label", name)
        days = QSpinBox()
        days.setRange(1, 365)
        days.setValue(90)
        days.setSuffix(" days")
        form.addRow("Works for", days)
        lay.addLayout(form)
        buttons = _ok_cancel(dlg, lay, "Make token")

        def accept():
            if not profile.currentData():
                return
            body = {"profileId": profile.currentData(), "label": name.text().strip(), "expiresInDays": days.value()}
            dlg.accept()
            tasks.run(lambda: self.state.api.request("POST", "/api/admin/tokens", json_body=body), self._made,
                      lambda e: QMessageBox.warning(self, "Tokens", _message(e)), owner=self)

        buttons.accepted.connect(accept)
        dlg.exec()

    def _made(self, result: dict) -> None:
        self.reload()
        token = (result or {}).get("token", "")
        dlg, lay = _dialog(self, "Token made", 560)
        lay.addWidget(label("Copy it now. It is shown only this once.", "Strong"))
        edit = QLineEdit(token)
        edit.setReadOnly(True)
        lay.addWidget(edit)
        row = QHBoxLayout()
        copied = label("", "Ok")

        def copy():
            QGuiApplication.clipboard().setText(token)
            copied.setText("✓ Copied")

        row.addWidget(button("Copy", "Primary", copy))
        row.addWidget(copied)
        row.addStretch(1)
        row.addWidget(button("Done", "", dlg.accept))
        lay.addLayout(row)
        dlg.exec()

    def _revoke(self) -> None:
        tok = self._current()
        if not tok:
            return
        who = (tok.get("profile") or {}).get("name", "")
        if QMessageBox.question(self, "Revoke token", f"Revoke this token for {who}? It stops working at once, in "
                                                      "the app, the extension and the agent.") != QMessageBox.Yes:
            return
        tid = tok["id"]
        tasks.run(lambda: self.state.api.request("DELETE", f"/api/admin/tokens/{tid}"), lambda _r: self.reload(),
                  lambda e: QMessageBox.warning(self, "Tokens", _message(e)), owner=self)


# ============================================================================ AI settings
class AiSettingsPage(_Page):
    def __init__(self, state: AppState):
        super().__init__(state, "AI settings", "The server's AI for resumes and cover letters: platform, model, key "
                                               "and the default prompts.")
        self.loaded: dict = {}
        self.saved = label("", "Ok")
        self.head.addWidget(self.saved, 0, Qt.AlignTop)
        self.save_btn = button("Save", "Primary", self._save)
        self.head.addWidget(self.save_btn, 0, Qt.AlignTop)

        card = Card("AI platform")
        form = QFormLayout()
        form.setVerticalSpacing(10)
        self.provider = QComboBox()
        for key, text in AI_PROVIDERS:
            self.provider.addItem(text, key)
        form.addRow("Platform", self.provider)
        model_row = QHBoxLayout()
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setMinimumWidth(320)
        model_row.addWidget(self.model, 1)
        self.models_btn = button("Load models", "", self._load_models, "List the models the key can use")
        model_row.addWidget(self.models_btn)
        form.addRow("Model", model_row)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        form.addRow("API key", self.key)
        self.remove_key = QCheckBox("Remove the saved key (use the server's environment key)")
        form.addRow("", self.remove_key)
        self.key_note = label("", "Muted", wrap=True)
        form.addRow("", self.key_note)
        card.body.addLayout(form)
        self.lay.addWidget(card)

        prompts = QHBoxLayout()
        prompts.setSpacing(14)
        self.system_prompt = QPlainTextEdit()
        self.cover_prompt = QPlainTextEdit()
        for title, edit in (("Resume prompt", self.system_prompt), ("Cover letter prompt", self.cover_prompt)):
            box = Card(title)
            box.body.addWidget(edit, 1)
            box.body.addWidget(label("Empty = the built-in default. A Profile's own prompt wins over this.", "Muted",
                                     wrap=True))
            prompts.addWidget(box, 1)
        self.lay.addLayout(prompts, 1)
        self.provider.currentIndexChanged.connect(lambda _i: self.model.clear())

    def reload(self) -> None:
        self.set_error("")
        self.saved.setText("")
        tasks.run(lambda: self.state.api.request("GET", "/api/admin/ai"), self._show, self.failed, owner=self)

    def _show(self, data: dict) -> None:
        self.loaded = data or {}
        self.provider.blockSignals(True)
        self.provider.setCurrentIndex(max(0, self.provider.findData(self.loaded.get("provider"))))
        self.provider.blockSignals(False)
        self.model.clear()
        self.model.setEditText(self.loaded.get("model") or "")
        self.system_prompt.setPlainText(self.loaded.get("systemPrompt") or "")
        self.cover_prompt.setPlainText(self.loaded.get("coverLetterPrompt") or "")
        self.key.clear()
        self.remove_key.setChecked(False)
        source = self.loaded.get("keySource")
        defaults = self.loaded.get("defaults") or {}
        self.key.setPlaceholderText("A key is saved — type to replace it" if source == "database"
                                    else "Paste the platform's API key")
        self.key_note.setText({
            "database": "Using the key saved here.",
            "environment": f"Using the server's {defaults.get('keyVariable', 'environment')} key.",
        }.get(source, "No key yet: the server can't make resumes itself. The app's Resume Maker still works "
                      "through ChatGPT, Claude or Gemini in Chrome."))
        self.remove_key.setVisible(source == "database")
        stamp = self.loaded.get("updatedAt")
        self.saved.setText(f"Last saved {_when(stamp)}" if stamp else "")

    def _load_models(self) -> None:
        body = {"provider": self.provider.currentData()}
        if self.key.text().strip():
            body["apiKey"] = self.key.text().strip()
        self.models_btn.setEnabled(False)

        def done(result: dict):
            self.models_btn.setEnabled(True)
            keep = self.model.currentText()
            self.model.clear()
            for m in (result or {}).get("models", []):
                self.model.addItem(m.get("displayName") or m.get("id"), m.get("id"))
            index = self.model.findData(keep)
            if index >= 0:
                self.model.setCurrentIndex(index)
            else:
                self.model.setEditText(keep or (result or {}).get("defaultModel", ""))

        def failed(error):
            self.models_btn.setEnabled(True)
            QMessageBox.warning(self, "Models", _message(error))

        tasks.run(lambda: self.state.api.request("POST", "/api/resume/models", json_body=body), done, failed,
                  owner=self)

    def _model_text(self) -> str:
        data = self.model.currentData()
        text = self.model.currentText().strip()
        return data if data and self.model.itemText(self.model.currentIndex()) == text else text

    def _save(self) -> None:
        old = self.loaded
        body: dict = {}
        if self.provider.currentData() != old.get("provider"):
            body["provider"] = self.provider.currentData()
        model = self._model_text()
        if model != (old.get("model") or ""):
            body["model"] = model or None
        for key, edit in (("systemPrompt", self.system_prompt), ("coverLetterPrompt", self.cover_prompt)):
            text = edit.toPlainText()
            if text.strip() != (old.get(key) or "").strip():
                body[key] = text if text.strip() else None
        if self.key.text().strip():
            body["apiKey"] = self.key.text().strip()
        elif self.remove_key.isChecked():
            body["apiKey"] = None
        if not body:
            self.saved.setText("Nothing changed")
            return
        self.save_btn.setEnabled(False)
        self.saved.setText("Saving…")

        def done(data):
            self.save_btn.setEnabled(True)
            self._show(data)
            self.saved.setText("✓ Saved")

        def failed(error):
            self.save_btn.setEnabled(True)
            self.saved.setText("")
            self.failed(error)

        tasks.run(lambda: self.state.api.request("PUT", "/api/admin/ai", json_body=body), done, failed, owner=self)


# ============================================================================ Pipeline
PIPELINE_COLUMNS = [
    ("Applied", ["Applied"]),
    ("Interviewing", [s for s in STATUSES if KIND[s] == "interview"]),
    ("Offer", [s for s in STATUSES if KIND[s] == "offer"]),
    ("Rejected", [s for s in STATUSES if KIND[s] == "failed"]),
]


def _all_bids(api, profile: str | None, statuses: list[str], sort: str = "bidDate", limit: int = 1000) -> list[dict]:
    """Every bid with these statuses (page by page, up to `limit`)."""
    out: list[dict] = []
    page = 1
    while len(out) < limit:
        params = {"page": page, "pageSize": 100, "sort": sort, "statuses": ",".join(statuses)}
        if profile and api.session.mode == "account":
            params["profileId"] = profile
        data = api.request("GET", "/api/bids", params=params, profile_id=profile) or {}
        out.extend(data.get("items", []))
        if page >= int(data.get("totalPages", 1)):
            break
        page += 1
    return out


class PipelinePage(_Page):
    def __init__(self, state: AppState):
        super().__init__(state, "Pipeline", "Applications past Draft, by stage. Click a card to change its status.")
        self.bids: dict[str, dict] = {}
        board = QHBoxLayout()
        board.setSpacing(12)
        self.columns: dict[str, tuple[QLabel, QListWidget]] = {}
        for title, _statuses in PIPELINE_COLUMNS:
            card = Card()
            card.body.setSpacing(8)
            head = QHBoxLayout()
            head.addWidget(label(title, "Strong"))
            head.addStretch(1)
            count = label("0", "Muted")
            head.addWidget(count)
            card.body.addLayout(head)
            lst = QListWidget()
            lst.setSpacing(3)
            lst.setWordWrap(True)
            lst.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
            lst.itemClicked.connect(self._clicked)
            card.body.addWidget(lst, 1)
            board.addWidget(card, 1)
            self.columns[title] = (count, lst)
        self.lay.addLayout(board, 1)
        state.profile_changed.connect(lambda _p: self.reload() if self._loaded_once else None)
        state.data_changed.connect(lambda: self.reload() if self.isVisible() else None)

    def reload(self) -> None:
        self.set_error("")
        api, profile = self.state.api, self.state.request_profile

        def fetch():
            return {title: _all_bids(api, profile, statuses, limit=300) for title, statuses in PIPELINE_COLUMNS}

        tasks.run(fetch, self._show, self.failed, owner=self)

    def _show(self, columns: dict[str, list[dict]]) -> None:
        self.bids = {}
        show_profile = not self.state.profile_id
        for title, (count, lst) in self.columns.items():
            rows = columns.get(title, [])
            count.setText(str(len(rows)))
            lst.clear()
            for bid in rows:
                self.bids[bid["id"]] = bid
                lines = [f"{bid.get('company', '')}", bid.get("role", "")]
                meta = [bid.get("status", "")]
                if show_profile and (bid.get("candidate") or {}).get("displayName"):
                    meta.append(bid["candidate"]["displayName"])
                interviews = bid.get("interviews") or []
                upcoming = [i for i in interviews if i.get("dateTime", "") >= datetime.now().strftime("%Y-%m-%dT%H:%M")]
                if upcoming:
                    meta.append("Next: " + _when(upcoming[0]["dateTime"]))
                elif bid.get("bidDate"):
                    meta.append(_when(bid["bidDate"], False))
                item = QListWidgetItem("\n".join([*lines, " · ".join(m for m in meta if m)]))
                item.setData(Qt.UserRole, bid["id"])
                item.setToolTip(f"{bid.get('company', '')} — {bid.get('role', '')}\n{bid.get('status', '')}")
                lst.addItem(item)

    def _clicked(self, item: QListWidgetItem) -> None:
        bid = self.bids.get(item.data(Qt.UserRole))
        if not bid:
            return
        lst = item.listWidget()
        menu = QMenu(self)
        if bid.get("url"):
            from .. import chrome

            menu.addAction("Open job", lambda: chrome.open_url(bid["url"]))
            menu.addSeparator()
        current = bid.get("status")
        for status in STATUSES:
            if status in GROUP_STARTS:
                menu.addSeparator()
            action = QAction(("✓  " if status == current else "     ") + status, menu)
            action.triggered.connect(lambda _=False, s=status: self._set_status(bid, s))
            menu.addAction(action)
        menu.exec(lst.viewport().mapToGlobal(lst.visualItemRect(item).bottomLeft()))

    def _set_status(self, bid: dict, status: str) -> None:
        if status == bid.get("status"):
            return
        api = self.state.api
        profile = (bid.get("candidate") or {}).get("id") if self.state.session.mode == "token" else None

        def done(_n):
            self.state.data_changed.emit()
            self.reload()

        tasks.run(lambda: api.set_status([bid["id"]], status, profile), done,
                  lambda e: QMessageBox.warning(self, "Could not change the status", _message(e)), owner=self)


# ============================================================================ Calendar
class CalendarPage(_Page):
    def __init__(self, state: AppState):
        super().__init__(state, "Calendar", "Interviews by day. Pick a day to see who is on it.")
        self.events: list[tuple[datetime, dict, dict]] = []
        row = QHBoxLayout()
        row.setSpacing(16)
        cal_card = Card()
        self.calendar = QCalendarWidget()
        self.calendar.setGridVisible(False)
        self.calendar.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        self.calendar.setMinimumSize(420, 340)
        self.calendar.selectionChanged.connect(self._day)
        cal_card.body.addWidget(self.calendar)
        today = button("Today", "", lambda: self.calendar.setSelectedDate(QDate.currentDate()))
        cal_card.body.addWidget(today, 0, Qt.AlignLeft)
        cal_card.body.addStretch(1)
        row.addWidget(cal_card)

        right = QVBoxLayout()
        right.setSpacing(12)
        day_card = Card()
        self.day_title = label("", "Strong")
        day_card.body.addWidget(self.day_title)
        self.day_list = QListWidget()
        self.day_list.setWordWrap(True)
        day_card.body.addWidget(self.day_list, 1)
        right.addWidget(day_card, 1)
        soon_card = Card("Coming up")
        self.soon_list = QListWidget()
        self.soon_list.setWordWrap(True)
        soon_card.body.addWidget(self.soon_list, 1)
        right.addWidget(soon_card, 1)
        row.addLayout(right, 1)
        self.lay.addLayout(row, 1)
        state.profile_changed.connect(lambda _p: self.reload() if self._loaded_once else None)

    def reload(self) -> None:
        self.set_error("")
        api, profile = self.state.api, self.state.request_profile
        statuses = INTERVIEW_STATUSES + [s for s in STATUSES if KIND[s] == "failed"]
        tasks.run(lambda: _all_bids(api, profile, statuses), self._show, self.failed, owner=self)

    def _show(self, bids: list[dict]) -> None:
        self.events = []
        for bid in bids:
            for round_ in bid.get("interviews") or []:
                try:
                    moment = datetime.fromisoformat(str(round_.get("dateTime", "")).replace("Z", ""))
                except ValueError:
                    continue
                self.events.append((moment, bid, round_))
        self.events.sort(key=lambda e: e[0])
        self.calendar.setDateTextFormat(QDate(), QTextCharFormat())
        mark = QTextCharFormat()
        mark.setFontWeight(700)
        mark.setForeground(QBrush(QColor(theme.colors()["accent"])))
        for moment, _b, _r in self.events:
            self.calendar.setDateTextFormat(QDate(moment.year, moment.month, moment.day), mark)
        now = datetime.now()
        self.soon_list.clear()
        for moment, bid, round_ in [e for e in self.events if e[0] >= now][:30]:
            self.soon_list.addItem(self._line(moment, bid, round_, with_day=True))
        if not self.soon_list.count():
            self.soon_list.addItem("No interviews coming up.")
        self._day()

    def _line(self, moment: datetime, bid: dict, round_: dict, with_day: bool = False) -> str:
        when = moment.strftime("%a %b %d · %H:%M" if with_day else "%H:%M")
        who = (bid.get("candidate") or {}).get("displayName", "")
        tail = f"  ·  {who}" if who and not self.state.profile_id else ""
        return f"{when}   {bid.get('company', '')} — {round_.get('stage', '')}\n{bid.get('role', '')}{tail}"

    def _day(self) -> None:
        picked = self.calendar.selectedDate()
        day = date(picked.year(), picked.month(), picked.day())
        self.day_title.setText(day.strftime("%A, %B %d"))
        self.day_list.clear()
        for moment, bid, round_ in self.events:
            if moment.date() == day:
                self.day_list.addItem(self._line(moment, bid, round_))
        if not self.day_list.count():
            self.day_list.addItem("No interviews this day.")
