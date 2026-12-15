"""The main screen: every application of the Profile, with Apply, Open job, status and documents in each row."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QMenu, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import chrome, tasks, theme
from ..config import PAGE_SIZES, config
from ..statuses import GROUP_STARTS, STATUSES, TABS, display_status
from ..state import AppState
from . import resume_actions
from .doc_viewer import DocViewer
from .icons import pixmap
from .widgets import Chip, CountTabs, Toast, button, icon_button, label, page_header, with_icon

COLUMNS = ["", "No.", "Company", "Role", "Location", "Found", "Status", "Resume", "Cover letter", "Actions"]
# Fixed columns (px) and how the rest of the width is shared by the text columns.
FIXED = {"": 44, "No.": 52, "Found": 76, "Status": 168, "Resume": 112, "Cover letter": 116, "Actions": 182}
CENTERED = {"", "No.", "Found", "Status", "Resume", "Cover letter", "Actions"}
SHARE = {"Company": 1.0, "Profile": 0.75, "Role": 1.45, "Location": 1.0}
MINIMUM = {"Company": 120, "Profile": 90, "Role": 140, "Location": 100}
# A click on one of these headers sorts the list by it (the server sorts: the list comes in pages);
# a second click, the other way round. Each starts its own way: names A-Z, newest date, made first.
SORT_KEYS = {"No.": "number", "Company": "company", "Profile": "candidate", "Role": "role", "Location": "location",
             "Found": "bidDate", "Status": "status", "Resume": "resume", "Cover letter": "coverLetter"}
SORT_START = {"bidDate": "desc", "resume": "desc", "coverLetter": "desc"}
# A page read ahead is shown by Next / a page number for this long; older, it is read again.
AHEAD_S = 30


class ApplicationsPage(QWidget):
    open_settings = Signal()
    counts_changed = Signal(dict)

    def __init__(self, state: AppState, maker):
        super().__init__()
        self.setObjectName("Page")
        self.state = state
        self.maker = maker
        self.tab = "ready"
        # Opens on Ready; the first counts move it to Draft when nothing is Ready.
        self._auto_tab = True
        self.page = 1
        self.sort_key = "number"
        self.sort_dir: str | None = None
        self.total = 0
        self.total_pages = 1
        self.rows: list[dict] = []
        self.checked: set[str] = set()
        self._version = ""
        self._undo = None
        self._load_seq = 0
        # The next page, read once this one is on screen: (query, data, when).
        self._ahead: tuple[tuple, dict, float] | None = None
        self._search_text = ""
        self._col: dict[str, int] = {}
        self._restore_kept()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 14)
        lay.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(page_header("Applications", "Jobs your scraper found for this profile. Apply, open or download "
                                                  "right from each row."), 1)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(400)
        self._search_timer.timeout.connect(lambda: self.reload(reset_page=True))
        self.refresh_btn = icon_button("refresh", "Refresh", lambda: self.reload())
        head.addWidget(self.refresh_btn, 0, Qt.AlignTop)
        self.review_btn = button("Review one by one", "", self._review,
                                 "Go through this tab's Resumes one by one: Looks fine, Remake or Delete")
        head.addWidget(self.review_btn, 0, Qt.AlignTop)
        self.add_btn = button("Add job", "", self._add_job, "Add a job by hand (opens the website form)")
        head.addWidget(self.add_btn, 0, Qt.AlignTop)
        lay.addLayout(head)

        self.tabs = CountTabs([(key, text) for key, text, _q in TABS], self.tab)
        self.tabs.changed.connect(self._pick_tab)
        tabs_row = QHBoxLayout()
        tabs_row.addWidget(self.tabs)
        tabs_row.addStretch(1)
        lay.addLayout(tabs_row)

        # The bar for ticked rows.
        self.bulk = QFrame()
        self.bulk.setObjectName("BulkBar")
        bl = QHBoxLayout(self.bulk)
        bl.setContentsMargins(14, 8, 14, 8)
        bl.setSpacing(8)
        self.bulk_label = label("", "Strong")
        bl.addWidget(self.bulk_label)
        self.apply_all_btn = button("Apply to all", "Primary", self._apply_checked)
        bl.addWidget(self.apply_all_btn)
        self.download_btn = button("Download resumes", "", self._download_checked)
        bl.addWidget(self.download_btn)
        bl.addWidget(button("Clear", "", self._clear_checked))
        bl.addWidget(label("Each job opens in its own Chrome tab. Press Alt+V there to fill it.", "Muted", wrap=True), 1)
        self.bulk.hide()
        lay.addWidget(self.bulk)

        card = QFrame()
        card.setObjectName("TableCard")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(1, 1, 1, 1)
        card_lay.setSpacing(0)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setWordWrap(False)
        self.table.setMouseTracking(True)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        hh = self.table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setFixedHeight(42)
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setSectionsClickable(True)
        hh.sectionClicked.connect(self._sort_clicked)
        self.table.verticalHeader().setDefaultSectionSize(64)
        # The scroll is kept a moment after it stops.
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setSingleShot(True)
        self._scroll_timer.setInterval(300)
        self._scroll_timer.timeout.connect(self._keep)
        self.table.verticalScrollBar().valueChanged.connect(lambda _v: self._scroll_timer.start())
        self.select_all = QCheckBox(hh)
        self.select_all.setToolTip("Select every Ready job on this page")
        self.select_all.toggled.connect(self._toggle_all)
        self.select_all.hide()
        hh.sectionResized.connect(lambda *_a: self._place_select_all())
        hh.geometriesChanged.connect(self._place_select_all)
        card_lay.addWidget(self.table)
        self.empty = label("", "Muted")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(80)
        self.empty.hide()
        card_lay.addWidget(self.empty)
        lay.addWidget(card, 1)

        pager = QHBoxLayout()
        pager.setSpacing(6)
        self.page_info = label("", "Strong")
        pager.addWidget(self.page_info)
        pager.addSpacing(14)
        pager.addWidget(label("Rows per page", "Muted"))
        self.per_page = QComboBox()
        self.per_page.setObjectName("PageSize")
        for n in PAGE_SIZES:
            self.per_page.addItem(str(n), n)
        self.per_page.setCurrentIndex(max(0, self.per_page.findData(config.page_size)))
        self.per_page.setToolTip("How many applications show on one page")
        self.per_page.setCursor(Qt.PointingHandCursor)
        self.per_page.activated.connect(self._pick_page_size)
        pager.addWidget(self.per_page)
        pager.addStretch(1)
        self.prev_btn = button("Prev", "Page", lambda: self._go(self.page - 1))
        pager.addWidget(self.prev_btn)
        self.pages_box = QHBoxLayout()
        self.pages_box.setSpacing(6)
        pager.addLayout(self.pages_box)
        self.next_btn = button("Next", "Page", lambda: self._go(self.page + 1))
        self.next_btn.setLayoutDirection(Qt.RightToLeft)
        pager.addWidget(self.next_btn)
        lay.addLayout(pager)

        self.toast = Toast()
        self.toast.undo.connect(self._run_undo)
        lay.addWidget(self.toast)
        self._style_icons()

        state.profile_changed.connect(self._profile_changed)
        state.data_changed.connect(self.reload)
        maker.job_changed.connect(lambda _j: self._refresh_doc_cells())
        maker.state_changed.connect(lambda _r: self._refresh_doc_cells())
        maker.made.connect(lambda _c: self.reload())

        self._poll = QTimer(self)
        self._poll.setInterval(20_000)
        self._poll.timeout.connect(self._check_version)
        self._poll.start()

    # ------------------------------------------------------------------ kept
    def _restore_kept(self) -> None:
        """The list as it was left on this computer (per account): tab, search, sort, page and scroll."""
        kept = config.kept("applications", self.state.account_key)
        if kept.get("tab") in {key for key, _t, _q in TABS}:
            self.tab = kept["tab"]
            self._auto_tab = False  # a kept tab is used as it is: no Ready → Draft choice
        if kept.get("sort") in SORT_KEYS.values():
            self.sort_key = kept["sort"]
            self.sort_dir = kept.get("dir") if kept.get("dir") in ("asc", "desc") else None
        page = kept.get("page")
        if isinstance(page, int) and page >= 1:
            self.page = page
        self._search_text = str(kept.get("search") or "").strip()
        scroll = kept.get("scroll")
        self._scroll_back = scroll if isinstance(scroll, int) and scroll > 0 else 0
        # The kept page is that Profile's: until the app has picked its Profile, nothing is kept or cut short.
        self._kept_profile = kept.get("profile") if isinstance(kept.get("profile"), str) else None
        self._profile_known = False

    @property
    def search_text(self) -> str:
        """The kept search, for the top bar's box when the app opens."""
        return self._search_text

    def _keep(self) -> None:
        if not self._profile_known:
            return
        config.set_kept("applications", self.state.account_key, {
            "tab": self.tab, "page": self.page, "sort": self.sort_key, "dir": self.sort_dir,
            "search": self._search_text, "profile": self.state.profile_id,
            "scroll": self._scroll_back or self.table.verticalScrollBar().value(),
        })

    def _profile_changed(self, profile: str) -> None:
        # The app's first Profile (the one it opened on): the kept page stays when it is the kept page's Profile.
        # Another Profile picked: from page 1.
        first = not self._profile_known
        self._profile_known = True
        self.reload(reset_page=not (first and profile == self._kept_profile))

    # ------------------------------------------------------------------ loading
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if config.page_size != getattr(self, "_shown_page_size", None):
            # The first time: as kept. Later, a new page size from Settings: from page 1.
            self.reload(reset_page=hasattr(self, "_shown_page_size"))

    def set_tab(self, tab: str) -> None:
        self._pick_tab(tab)
        self.tabs.set_current(tab)

    def _pick_tab(self, tab: str) -> None:
        self._auto_tab = False
        self.tab = tab
        self.checked.clear()
        self.reload(reset_page=True)

    def _pick_page_size(self, _index: int) -> None:
        size = int(self.per_page.currentData())
        if size != config.page_size:
            # Keep the first row in view: open the page that holds it at the new size.
            first = (self.page - 1) * config.page_size
            config.page_size = size
            self.page = first // size + 1
            self.reload()

    def _go(self, page: int) -> None:
        if 1 <= page <= self.total_pages and page != self.page:
            self.page = page
            self.reload(paging=True)

    def _query(self) -> dict:
        return next(q for key, _t, q in TABS if key == self.tab)

    def _params(self, page: int) -> dict:
        """One page of the table as the server is asked for it (the tab, search, sort and Profile)."""
        query = self._query()
        params = {"page": page, "pageSize": config.page_size, "sort": self.sort_key}
        if self.sort_dir:
            params["dir"] = self.sort_dir
        if query.get("statuses"):
            params["statuses"] = ",".join(query["statuses"])
        for key in ("hasResume", "needsRemake"):
            if query.get(key):
                params[key] = query[key]
        if self._search_text:
            params["search"] = self._search_text
        profile = self.state.request_profile
        if profile and self.state.api.session.mode == "account":
            params["profileId"] = profile
        return params

    def _ahead_key(self, params: dict) -> tuple:
        return (self.state.request_profile, tuple(sorted((k, str(v)) for k, v in params.items())))

    def reload(self, reset_page: bool = False, paging: bool = False) -> None:
        """The table read again; `paging` (Next, Previous, a page number): only the rows, not the tabs' counts."""
        if reset_page:
            self.page = 1
        if not self.state.profiles and self.state.session.mode == "token":
            return
        self._load_seq += 1
        seq = self._load_seq
        self._shown_page_size = config.page_size
        profile = self.state.request_profile
        params = self._params(self.page)
        api = self.state.api
        # The page read ahead (half a minute old at most): shown at once, no wait.
        ahead, self._ahead = self._ahead, None
        if paging and ahead and ahead[0] == self._ahead_key(params) and time.monotonic() - ahead[2] < AHEAD_S:
            self._loaded(seq, ahead[1], self._version)
            return

        def fetch():
            data = api.request("GET", "/api/bids", params=params, profile_id=profile)
            version = ""
            try:
                version = api.bids_version(profile)
            except Exception:  # noqa: BLE001 - the version is only for auto-refresh
                pass
            return data, version

        tasks.run(fetch, lambda result: self._loaded(seq, *result), self._failed, owner=self)
        if not paging:
            # The counts do not change from page to page.
            self._load_counts(profile)
        self._keep()

    def _read_ahead(self) -> None:
        """The next page, read quietly once this one is on screen, so Next shows it at once."""
        if self.page >= self.total_pages:
            return
        profile = self.state.request_profile
        params = self._params(self.page + 1)
        key = self._ahead_key(params)
        api = self.state.api

        def keep(data: dict) -> None:
            # Still the next page of what is on screen (not another tab, search, Profile or page by now).
            if self._ahead_key(self._params(self.page + 1)) == key:
                self._ahead = (key, data, time.monotonic())

        tasks.run(lambda: api.request("GET", "/api/bids", params=params, profile_id=profile), keep, lambda _e: None,
                  owner=self)

    def _load_counts(self, profile: str | None) -> None:
        api = self.state.api

        def one(q: dict) -> int | None:
            params = {"page": 1, "pageSize": 1}
            if q.get("statuses"):
                params["statuses"] = ",".join(q["statuses"])
            for name in ("hasResume", "needsRemake"):
                if q.get(name):
                    params[name] = q[name]
            if profile and api.session.mode == "account":
                params["profileId"] = profile
            try:
                data = api.request("GET", "/api/bids", params=params, profile_id=profile)
            except Exception:  # noqa: BLE001 - an older server without a filter: no count
                return None
            return int((data or {}).get("total", 0))

        def fetch():
            # Every tab's count asked at once, not one after another.
            with ThreadPoolExecutor(max_workers=len(TABS)) as pool:
                totals = list(pool.map(lambda tab: one(tab[2]), TABS))
            return {key: n for (key, _t, _q), n in zip(TABS, totals) if n is not None}

        tasks.run(fetch, self._counts_loaded, lambda _e: None, owner=self)

    def _counts_loaded(self, counts: dict) -> None:
        self.tabs.set_counts(counts)
        self.counts_changed.emit(counts)
        if self._auto_tab:
            self._auto_tab = False
            if self.tab == "ready" and not counts.get("ready"):
                self.set_tab("draft")

    def _loaded(self, seq: int, data: dict, version: str) -> None:
        if seq != self._load_seq:
            return
        self.state.mark_online()
        self._version = version
        self.rows = list((data or {}).get("items", []))
        self.total = int((data or {}).get("total", len(self.rows)))
        self.total_pages = max(1, int((data or {}).get("totalPages", 1)))
        if not self._profile_known:
            # Read before the app picked its Profile (All Profiles for a moment): the kept page is left alone.
            self._render()
            return
        if self.page > self.total_pages:
            # Fewer pages than when it was left: the last one.
            self.page = self.total_pages
            self.reload()
            return
        self._render()
        self._keep()
        if self._scroll_back:
            # Opened again: the table scrolled where it was.
            top, self._scroll_back = self._scroll_back, 0
            QTimer.singleShot(0, lambda: self.table.verticalScrollBar().setValue(top))
        self._read_ahead()

    def _failed(self, error: Exception) -> None:
        self.state.report_error(error)
        self.rows = []
        self.total = 0
        self._render(message=getattr(error, "message", str(error)))

    def _check_version(self) -> None:
        if not self.isVisible() or not self._version:
            return
        profile = self.state.request_profile

        def changed(version: str) -> None:
            if version and version != self._version:
                self.reload()

        tasks.run(lambda: self.state.api.bids_version(profile), changed, self.state.report_error, owner=self)

    # ------------------------------------------------------------------ table
    def set_search(self, text: str) -> None:
        """The top bar's search box."""
        self._search_text = text.strip()
        self._search_timer.start()

    def _style_icons(self) -> None:
        """Icons in the current theme's colours (called again after a theme change)."""
        with_icon(self.prev_btn, "chevron-left", "text", 14)
        with_icon(self.next_btn, "chevron-right", "text", 14)
        with_icon(self.add_btn, "plus")
        with_icon(self.download_btn, "download")
        with_icon(self.apply_all_btn, "play", "accent_fg", 11)
        with_icon(self.refresh_btn, "refresh", "text", 16)

    def _review(self) -> None:
        from .review import open_review

        title = next((t for key, t, _q in TABS if key == self.tab), "Applications")
        open_review(self, self.state, self._query(), f"Review · {title}")

    def _add_job(self) -> None:
        chrome.open_url(f"{self.state.session.server}/applications/new")

    def _sort_way(self) -> str:
        return self.sort_dir or SORT_START.get(self.sort_key, "asc")

    def _sort_clicked(self, index: int) -> None:
        name = next((n for n, i in getattr(self, "_col", {}).items() if i == index), None)
        key = SORT_KEYS.get(name or "")
        if not key:
            return
        if key == self.sort_key:
            self.sort_dir = "desc" if self._sort_way() == "asc" else "asc"
        else:
            self.sort_key, self.sort_dir = key, None
        self.reload(reset_page=True)

    def _render(self, message: str = "") -> None:
        c = theme.colors()
        self._style_icons()
        self.tabs.set_current(self.tab)
        show_profile = not self.state.profile_id and self.state.session.mode == "account"
        cols = list(COLUMNS)
        if show_profile:
            cols.insert(cols.index("Company") + 1, "Profile")
        self.table.clear()
        self.table.setColumnCount(len(cols))
        for i, name in enumerate(cols):
            key = SORT_KEYS.get(name)
            arrow = ""
            if key and key == self.sort_key:
                arrow = "  ↑" if self._sort_way() == "asc" else "  ↓"
            head = QTableWidgetItem(name.upper() + arrow)
            if key:
                head.setToolTip(f"Sorted by {name.lower()} · click for the other way round" if arrow else f"Sort by {name.lower()}")
            head.setTextAlignment((Qt.AlignHCenter if name in CENTERED else Qt.AlignLeft) | Qt.AlignVCenter)
            self.table.setHorizontalHeaderItem(i, head)
        self._col = {name: i for i, name in enumerate(cols)}
        self.table.setRowCount(len(self.rows))
        self._company_labels: list[tuple[QLabel, str]] = []
        for r, bid in enumerate(self.rows):
            self._fill_row(r, bid, show_profile, c)
        self._fit_columns()

        self.table.setVisible(bool(self.rows))
        self.empty.setVisible(not self.rows)
        self.empty.setText(message or "No applications here yet.")
        start = (self.page - 1) * config.page_size + 1 if self.rows else 0
        end = start + len(self.rows) - 1 if self.rows else 0
        self.page_info.setText(f"Showing {start}–{end} of {self.total:,}" if self.rows else "No applications")
        self.per_page.setCurrentIndex(max(0, self.per_page.findData(config.page_size)))
        self._render_pages()
        self._update_bulk()
        self._place_select_all()

    def _fill_row(self, r: int, bid: dict, show_profile: bool, c: dict) -> None:
        col = self._col
        bid_id = bid["id"]
        label_text, kind = display_status(bid)

        box = QWidget()
        bl = QHBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setAlignment(Qt.AlignCenter)
        if kind == "ready":
            cb = QCheckBox()
            cb.setChecked(bid_id in self.checked)
            cb.setToolTip(f"Select {bid.get('company', '')}")
            cb.toggled.connect(lambda on, i=bid_id: self._toggle(i, on))
            bl.addWidget(cb)
        self.table.setCellWidget(r, col[""], box)

        # Position in the list (1, 2, 3, … continuing across pages), not the job's own number.
        order = self._item(str((self.page - 1) * config.page_size + r + 1), c["muted"])
        order.setTextAlignment(Qt.AlignCenter)
        self.table.setItem(r, col["No."], order)

        who = QWidget()
        wl = QVBoxLayout(who)
        wl.setContentsMargins(3, 0, 6, 0)
        wl.setSpacing(1)
        wl.setAlignment(Qt.AlignVCenter)
        name = QLabel(str(bid.get("company", "")))
        name.setObjectName("Strong")
        name.setToolTip(name.text())
        self._company_labels.append((name, name.text()))
        wl.addWidget(name)
        self.table.setCellWidget(r, col["Company"], who)
        if show_profile:
            self.table.setItem(r, col["Profile"], self._item((bid.get("candidate") or {}).get("displayName", ""), c["muted"]))
        role = self._item(str(bid.get("role", "")), c["text"])
        role.setToolTip(role.text())
        self.table.setItem(r, col["Role"], role)
        location = self._item(str(bid.get("location", "")), c["muted"])
        location.setToolTip(location.text())
        self.table.setItem(r, col["Location"], location)
        found = self._item(_short_date(bid.get("bidDate")), c["muted"])
        found.setTextAlignment(Qt.AlignCenter)
        self.table.setItem(r, col["Found"], found)

        chip_box = QWidget()
        cl = QHBoxLayout(chip_box)
        cl.setContentsMargins(0, 0, 0, 0)
        chip = Chip(label_text, kind, clickable=True)
        chip.setToolTip("Change status")
        chip.clicked.connect(lambda _=False, b=bid, w=chip: self._status_menu(b, w))
        cl.addStretch(1)
        cl.addWidget(chip)
        cl.addStretch(1)
        self.table.setCellWidget(r, col["Status"], chip_box)

        self.table.setCellWidget(r, col["Resume"], self._doc_cell(bid, "resume"))
        self.table.setCellWidget(r, col["Cover letter"], self._doc_cell(bid, "cover-letter"))

        actions = QWidget()
        al = QHBoxLayout(actions)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(8)
        al.addStretch(1)
        open_btn = icon_button("external", "Open job post", lambda _=False, b=bid: self._open_job(b))
        open_btn.setEnabled(bool(bid.get("jobUrl")))
        al.addWidget(open_btn)
        if kind == "ready":
            apply_btn = with_icon(button("Apply", "Primary", lambda _=False, b=bid: self._apply([b]),
                                         f"Apply to {bid.get('company', '')}"), "play", "accent_fg", 11)
            apply_btn.setFixedHeight(32)
            al.addWidget(apply_btn)
        elif bid.get("status") == "Draft":
            off = button("Apply", "Primary", None, "Resume not ready yet")
            off.setFixedHeight(32)
            off.setEnabled(False)
            al.addWidget(off)
        else:
            al.addWidget(self._state_label("check", "Applied", c["muted"], c["muted"]))
        more = icon_button("more", "Check, remake or delete the Resume and cover letter")
        more.setMenu(resume_actions.actions_menu(self, self.state, bid, None, self._view))
        al.addWidget(more)
        al.addStretch(1)
        self.table.setCellWidget(r, col["Actions"], actions)

    @staticmethod
    def _item(text: str, color: str) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setForeground(QColor(color))
        item.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        return item

    @staticmethod
    def _state_label(icon_name: str, text: str, icon_color: str, text_color: str, bold: bool = False) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        pic = QLabel()
        pic.setPixmap(pixmap(icon_name, icon_color, 15, 2.2))
        lay.addWidget(pic)
        words = QLabel(text)
        words.setStyleSheet(f"color: {text_color}; font-weight: {600 if bold else 500};")
        lay.addWidget(words)
        return box

    def _doc_cell(self, bid: dict, kind: str) -> QWidget:
        c = theme.colors()
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addStretch(1)
        has = bool(bid.get("hasResume") if kind == "resume" else bid.get("hasCoverLetter"))
        job = self.maker.job
        if has and bid.get("remakeRequested"):
            # A remake: the old one stays until the new one is saved.
            if job and str(job.number) == str(bid.get("number")):
                lay.addWidget(self._state_label("spinner", "Remaking…", c["accent"], c["accent"], True))
            else:
                queued = self._state_label("clock", "Remake", c["muted"], c["muted"])
                queued.setToolTip("Queued for a remake. The current one stays until the new one is saved.")
                lay.addWidget(queued)
        elif has and resume_actions.reasons_of(bid, kind):
            flag = button("Remake?", "Ghost", lambda _=False, b=bid, k=kind: self._view(b, k),
                          resume_actions.reasons_tip(resume_actions.reasons_of(bid, kind)))
            flag.setIcon(QIcon(pixmap("alert", c["danger"], 15, 2.2)))
            flag.setIconSize(QSize(15, 15))
            flag.setStyleSheet(f"QPushButton {{ color: {c['danger']}; font-weight: 600; }}")
            lay.addWidget(flag)
        elif has:
            link = button("Ready", "Ghost", lambda _=False, b=bid, k=kind: self._view(b, k),
                          "Open the preview (PDF / Word download)")
            link.setIcon(QIcon(pixmap("check", c["ok"], 15, 2.4)))
            link.setIconSize(QSize(15, 15))
            link.setStyleSheet(f"QPushButton {{ color: {c['text']}; font-weight: 500; }}")
            lay.addWidget(link)
        else:
            if job and str(job.number) == str(bid.get("number")) and bid.get("status") == "Draft":
                lay.addWidget(self._state_label("spinner", "Making…", c["accent"], c["accent"], True))
            elif bid.get("autoMakeRequested"):
                up = self._state_label("clock", "Up next", c["accent"], c["accent"])
                up.setToolTip("Asked for with Make: made before every other application.")
                lay.addWidget(up)
            elif self.maker.running and bid.get("status") == "Draft" and not bid.get("hasResume"):
                lay.addWidget(self._state_label("clock", "In queue", c["muted"], c["muted"]))
            elif bid.get("status") != "Skip" and (bid.get("jobDescription") or "").strip():
                # Make: the Resume and letter (or the letter, when the Resume is there), now.
                make = button("Make", "Ghost", lambda _=False, b=bid: self._make(b),
                              "Make the Resume and cover letter now" if not bid.get("hasResume") else "Make the cover letter now")
                make.setStyleSheet(f"QPushButton {{ color: {c['accent']}; font-weight: 600; }}")
                lay.addWidget(make)
            else:
                lay.addWidget(label("—", "Faint"))
        lay.addStretch(1)
        return box

    def _make(self, bid: dict) -> None:
        """Make: in "Chrome + Romva Apply" mode this computer makes it now (its Romva Apply picks it up within
        half a minute, even without Start); otherwise it goes first in the queue. The server refuses a Romva Apply
        token for another Profile than the application's, and says what to do."""
        from .. import browser

        body: dict = {}
        if config.maker_engine == "browser":
            if not browser.extension_installed():
                QMessageBox.information(self, "Make", "Add Romva Apply to the app's Chrome first: Settings → "
                                                      "Add Romva Apply…, then paste your Profile's token in it.")
                return
            body["worker"] = browser.worker_name()

        def done(_r) -> None:
            bid["autoMakeRequested"] = True
            self._refresh_doc_cells()
            # Romva Apply runs inside the app's Chrome: it must be open to make it.
            if body and not browser.is_running():
                browser.open_urls(f"{config.server_url}/applications")

        def failed(error) -> None:
            QMessageBox.warning(self, "Make", f"{bid.get('company', 'This application')}: {getattr(error, 'message', error)}")

        tasks.run(lambda: self.state.api.request("POST", f"/api/auto-make/jobs/{bid['id']}/request",
                                                 json_body=body or None,
                                                 profile_id=resume_actions.bid_profile(self.state, bid)),
                  done, failed, owner=self)

    def _refresh_doc_cells(self) -> None:
        if not self._col:
            return
        for r, bid in enumerate(self.rows):
            self.table.setCellWidget(r, self._col["Resume"], self._doc_cell(bid, "resume"))
            self.table.setCellWidget(r, self._col["Cover letter"], self._doc_cell(bid, "cover-letter"))

    def _fit_columns(self) -> None:
        """Fixed columns keep their width; Company, Profile, Role and Location share the rest."""
        if not self._col:
            return
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Fixed)
        spare = self.table.viewport().width() - sum(FIXED.get(n, 0) for n in self._col)
        flex = [n for n in self._col if n in SHARE]
        total = sum(SHARE[n] for n in flex) or 1
        for name, i in self._col.items():
            if name in SHARE:
                width = max(MINIMUM[name], int(spare * SHARE[name] / total))
            else:
                width = FIXED.get(name, 110)
            self.table.setColumnWidth(i, width)
        # Long company names end in "…" (the full name is in the tooltip).
        room = self.table.columnWidth(self._col["Company"]) - 14
        for name_label, full in getattr(self, "_company_labels", []):
            name_label.setText(name_label.fontMetrics().elidedText(full, Qt.ElideRight, room))
        self._place_select_all()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        QTimer.singleShot(0, self._fit_columns)

    def _render_pages(self) -> None:
        while self.pages_box.count():
            item = self.pages_box.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        for p in _page_window(self.page, self.total_pages):
            if p is None:
                self.pages_box.addWidget(label("…", "Muted"))
                continue
            btn = button(str(p), "Page", lambda _=False, n=p: self._go(n))
            btn.setCheckable(True)
            btn.setChecked(p == self.page)
            self.pages_box.addWidget(btn)
        self.prev_btn.setEnabled(self.page > 1)
        self.next_btn.setEnabled(self.page < self.total_pages)

    def _place_select_all(self) -> None:
        ready = [b for b in self.rows if display_status(b)[1] == "ready"]
        if not self._col or not ready or not self.table.isVisible():
            self.select_all.hide()
            return
        hh = self.table.horizontalHeader()
        x = hh.sectionViewportPosition(self._col[""])
        size = self.select_all.sizeHint()
        self.select_all.move(x + (hh.sectionSize(self._col[""]) - size.width()) // 2, (hh.height() - size.height()) // 2)
        self.select_all.blockSignals(True)
        self.select_all.setChecked(all(b["id"] in self.checked for b in ready))
        self.select_all.blockSignals(False)
        self.select_all.show()
        self.select_all.raise_()

    def _toggle_all(self, on: bool) -> None:
        ready = {b["id"] for b in self.rows if display_status(b)[1] == "ready"}
        if on:
            self.checked |= ready
        else:
            self.checked -= ready
        self._render()

    # ------------------------------------------------------------------ actions
    def _toggle(self, bid_id: str, on: bool) -> None:
        (self.checked.add if on else self.checked.discard)(bid_id)
        self._update_bulk()

    def _update_bulk(self) -> None:
        visible = {b["id"] for b in self.rows}
        self.checked &= visible
        n = len(self.checked)
        self.bulk.setVisible(n > 0)
        self.bulk_label.setText(f"{n} selected")
        self.apply_all_btn.setText(f"Apply to all {n}")

    def _clear_checked(self) -> None:
        self.checked.clear()
        self._render()

    def _selected_bids(self) -> list[dict]:
        return [b for b in self.rows if b["id"] in self.checked]

    def _apply_checked(self) -> None:
        self._apply(self._selected_bids())

    def _apply(self, bids: list[dict]) -> None:
        bids = [b for b in bids if b.get("jobUrl")]
        if not bids:
            self.toast.show_message("These applications have no job link.")
            return
        chrome.apply([b["id"] for b in bids])
        what = bids[0]["company"] if len(bids) == 1 else f"{len(bids)} jobs"
        where = "in Chrome" if len(bids) == 1 else "in Chrome tabs"
        self._change_status(bids, "Applied",
                            f"Opened {what} {where}. Press Alt+V to fill the form, then Submit. Marked as Applied.")
        self.checked -= {b["id"] for b in bids}

    def _open_job(self, bid: dict) -> None:
        if bid.get("jobUrl"):
            chrome.open_url(bid["jobUrl"])

    def _view(self, bid: dict, kind: str) -> None:
        DocViewer(self.state, bid, kind, self).exec()

    def _status_menu(self, bid: dict, anchor: QPushButton) -> None:
        menu = QMenu(self)
        current = bid.get("status")
        for status in STATUSES:
            if status in GROUP_STARTS:
                menu.addSeparator()
            action = QAction(("✓  " if status == current else "     ") + status, menu)
            action.triggered.connect(lambda _=False, s=status: self._change_status([bid], s, None))
            menu.addAction(action)
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _change_status(self, bids: list[dict], status: str, message: str | None) -> None:
        if not bids:
            return
        previous = {b["id"]: b.get("status", "Draft") for b in bids}
        ids = list(previous)
        profile = self._profile_for(bids)
        api = self.state.api

        def done(_n) -> None:
            text = message or f"{bids[0]['company']}: status changed to {status}."
            self._undo = lambda: self._restore(previous, profile)
            self.toast.show_message(text, can_undo=True)
            self.state.data_changed.emit()

        def failed(error: Exception) -> None:
            self.state.report_error(error)
            QMessageBox.warning(self, "Could not change the status", getattr(error, "message", str(error)))

        tasks.run(lambda: api.set_status(ids, status, profile), done, failed, owner=self)

    def _restore(self, previous: dict[str, str], profile: str | None) -> None:
        api = self.state.api
        by_status: dict[str, list[str]] = {}
        for bid_id, status in previous.items():
            by_status.setdefault(status, []).append(bid_id)

        def run():
            for status, ids in by_status.items():
                api.set_status(ids, status, profile)

        tasks.run(run, lambda _r: (self.toast.show_message("Undone."), self.state.data_changed.emit()),
                  lambda e: QMessageBox.warning(self, "Could not undo", getattr(e, "message", str(e))), owner=self)

    def _run_undo(self) -> None:
        if self._undo:
            undo, self._undo = self._undo, None
            undo()

    def _profile_for(self, bids: list[dict]) -> str | None:
        if self.state.session.mode == "token":
            return (bids[0].get("candidate") or {}).get("profileId") or self.state.request_profile
        return self.state.request_profile

    def _download_checked(self) -> None:
        bids = [b for b in self._selected_bids() if b.get("hasResume")]
        if not bids:
            return
        folder = QFileDialog.getExistingDirectory(self, "Save the resumes in…")
        if not folder:
            return
        api = self.state.api

        def run():
            saved = 0
            for b in bids:
                profile = (b.get("candidate") or {}).get("profileId") or self.state.request_profile
                data, name = api.document(b["id"], "resume", "pdf", profile)
                target = Path(folder) / f"{_safe(b.get('company', 'company'))} - {name}"
                target.write_bytes(data)
                saved += 1
            return saved

        tasks.run(run, lambda n: self.toast.show_message(f"Saved {n} resume(s) to {folder}."),
                  lambda e: QMessageBox.warning(self, "Download failed", getattr(e, "message", str(e))), owner=self)


def _short_date(value) -> str:
    text = str(value or "")[:10]
    if len(text) == 10:
        months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        try:
            return f"{months[int(text[5:7]) - 1]} {int(text[8:10])}"
        except (ValueError, IndexError):
            return text
    return text


def _page_window(page: int, total: int) -> list[int | None]:
    if total <= 7:
        return list(range(1, total + 1))
    pages: list[int | None] = [1]
    start, end = max(2, page - 1), min(total - 1, page + 1)
    if start > 2:
        pages.append(None)
    pages.extend(range(start, end + 1))
    if end < total - 1:
        pages.append(None)
    pages.append(total)
    return pages


def _safe(text: str) -> str:
    return "".join(ch for ch in text if ch.isalnum() or ch in " -_").strip()[:60] or "file"

