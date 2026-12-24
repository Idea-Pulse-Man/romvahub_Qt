"""The Upwork area: Upwork Dashboard and Upwork Jobs (the jobs the betaU extension saves), and the waiting page.

An Upwork User sees the jobs they saved; the Upwork Admin sees everyone's and can pick one user. Deleting a job
moves it to the Trash: it can be put back, and the server removes it for good 10 days later.

Live, like Vollna: when betaU saves a job the server says so at once (`LiveJobs`), and the new job appears at the
top of Jobs without a reload, highlighted for a few seconds. Elsewhere in the list (another page, a search, a
filter) a "3 new jobs · Show" button appears instead. The Dashboard's numbers follow.
"""

from __future__ import annotations

import re
import threading
import time
import webbrowser
from datetime import datetime, timezone

from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QTimeZone, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialogButtonBox, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMenu, QMessageBox,
    QPlainTextEdit, QScrollArea, QSizePolicy, QTextBrowser, QVBoxLayout, QWidget,
)

from .. import tasks, theme
from ..config import config
from ..state import AppState
from .admin import _boxed, _dialog, _item, _message, _Page, _table, _when
from .widgets import Card, Segmented, button, label, page_header, stat_card

STATUSES = [("new", "New"), ("saved", "Saved"), ("applied", "Applied"), ("reply", "Reply"), ("warm", "Warm"), ("flagged", "Flagged"), ("skipped", "Skipped")]
STATUS_NAME = dict(STATUSES)
PAGE_SIZE = 25
# A page read ahead is shown by Next / Previous for this long; older, it is read again.
AHEAD_S = 30


def _query_key(params: dict) -> tuple:
    """A list query as something to compare: the same filters, sort and page."""
    return tuple(sorted((k, str(v)) for k, v in params.items()))


def _tz() -> str:
    """The computer's time zone as an IANA name (Qt maps Windows' names), for "today" and the per-day chart."""
    try:
        name = bytes(QTimeZone.systemTimeZoneId()).decode()
        return name or "America/New_York"
    except Exception:  # noqa: BLE001
        return "America/New_York"


def _money(value, cents: bool = False) -> str:
    if value is None:
        return "—"
    return f"${value:,.2f}" if cents else f"${value:,.0f}"


def _short_money(value) -> str:
    if value is None:
        return "—"
    if value >= 1_000_000:
        return f"${value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"${value / 1_000:.0f}K" if value >= 10_000 else f"${value / 1_000:.1f}K"
    return f"${value:,.0f}"


def _client_label(c: dict):
    """The client's name, with the others the reviews name: "Jorge (also Carlos, Sofia)"."""
    name = c.get("name")
    if not name:
        return None
    others = [n for n in (c.get("names") or []) if n != name]
    return f"{name} (also {', '.join(others)})" if others else name


def pay_label(job: dict) -> str:
    kind = job.get("payType")
    if kind == "fixed":
        return f"Fixed {_money(job.get('fixedBudget'))}" if job.get("fixedBudget") is not None else "Fixed"
    if kind == "hourly":
        lo, hi = job.get("hourlyMin"), job.get("hourlyMax")
        if lo is not None and hi is not None:
            return f"{_money(lo, True)}–{_money(hi, True)}/hr"
        if lo is not None or hi is not None:
            return f"{_money(lo if lo is not None else hi, True)}/hr"
        return "Hourly"
    return "—"


def _dark() -> bool:
    return theme.colors().get("name") == "dark"


def _plain(n) -> str:
    """14 → "14", 6.25 → "6.25", 1000 → "1,000"."""
    return f"{n:,.0f}" if float(n).is_integer() else f"{n:,.2f}"


def ready_text(job: dict) -> str:
    """After the title, where the job stands: its email in the send queue and when it goes, Reply/Warm/Flagged/Skipped,
    Sent, Applied (no email from romva), Ready (proposal cards 2-4 done), else New or Saved. As the website's JobBadge."""
    mail = job.get("outgoing")
    if mail:
        try:
            at = datetime.fromisoformat((mail.get("at") or "").replace("Z", "+00:00")).astimezone()
        except ValueError:
            return "✉ Sending…"
        clock = at.strftime("%I:%M %p").lstrip("0")
        day = "" if at.date() == datetime.now().date() else f"{at.strftime('%b')} {at.day}, "
        return f"✉ Queued · {day}{clock}"
    status = job.get("status") or "new"
    if status in ("reply", "warm", "flagged", "skipped"):
        return f"• {STATUS_NAME[status]}"
    if job.get("emailedAt"):
        return "✉ Sent"
    if status != "applied" and job.get("readyToBid"):
        return "✓ Ready"
    return f"• {STATUS_NAME.get(status, status)}"


def short_pay(job: dict) -> str:
    """The list's Budget, short like the website: hourly "14 - 28" (no $ or /hr), fixed "$150"."""
    kind = job.get("payType")
    if kind == "fixed":
        return _money(job.get("fixedBudget")) if job.get("fixedBudget") is not None else "fixed price"
    if kind == "hourly":
        rates = list(dict.fromkeys(n for n in (job.get("hourlyMin"), job.get("hourlyMax")) if n is not None))
        return " - ".join(_plain(n) for n in rates) if rates else "hourly"
    return "not specified"


def company_info(c: dict) -> tuple[str, str | None, str]:
    """The client's company, as the website's companyInfo: (main, more, kind).

    Only a name or a website is the company: a size ("2 people") or an industry is not (the user, 12-08).
    kind "named": the company's own name or website, the one thing that stands out (violet, bold);
    "none": "Not shown" (a company Upwork does not name) or "Individual", greyed, with the size and industry in more.
    """
    size = (c.get("companySize") or "").strip()
    individual = "individual" in size.lower()
    sizes = [] if individual else [part.strip() for part in re.split(r"[()]", size)]
    name = c.get("company") or c.get("website")
    more = " · ".join(v for v in [c.get("website") if c.get("company") else None, *sizes, c.get("industry")] if v) or None
    if name:
        return name, more, "named"
    company = not individual and (size or c.get("industry") or (c.get("spent") or 0) >= 100_000
                                  or (c.get("hires") or 0) >= 50)
    return ("Not shown" if company else "Individual"), more, "none"


ROLE_WORDS = {"ceo": "CEO", "founder": "Founder", "cofounder": "Co-founder", "owner": "Owner"}


def company_role(person: dict) -> str | None:
    """The person's role in the company ("Founder & CEO"), when known; "Job poster" alone is not one."""
    title = (person.get("title") or "").strip()
    if title and title.lower() != "job poster":
        return title
    return ROLE_WORDS.get(person.get("role") or "")


def client_person(job: dict) -> dict | None:
    """The client's own card among the people: the same first name ("Justin" → "Justin Burns"); a client
    with no name: the person picked, else the job poster."""
    people = job.get("people") or []
    name = ((job.get("client") or {}).get("name") or "").strip().lower()
    first = name.split()[0] if name else ""
    if first:
        # A named client: only their own card (another person's role is not theirs).
        return next((p for p in people if (p.get("name") or "").strip().lower().split()[:1] == [first]), None)
    return next((p for p in people if p.get("right")), None) or next((p for p in people if p.get("role") == "poster"), None)


def job_pay_lines(job: dict) -> str:
    """The pay line under the title, as the website's jobPayLines: "Hourly rate: $14.00–$28.00/hr" or
    "Fixed price: $150" (no hours per week: the user's wish)."""
    kind = job.get("payType")
    if kind == "fixed":
        budget = job.get("fixedBudget")
        return f"Fixed price: {_money(budget) if budget is not None else 'not specified'}"
    if kind != "hourly":
        return ""
    rate = pay_label(job)
    return f"Hourly rate: {'not specified' if rate == 'Hourly' else rate}"


def job_copy_text(job: dict) -> str:
    """Copy job: the title, the pay (hourly rate or fixed price), the whole description and the skills."""
    parts = [(job.get("title") or "").strip(), job_pay_lines(job), (job.get("description") or job.get("snippet") or "").strip()]
    if job.get("skills"):
        parts.append("Skills: " + ", ".join(job["skills"]))
    return "\n\n".join(p for p in parts if p)


def _ago(value: str | None) -> str:
    if not value:
        return "—"
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    minutes = int((datetime.now(timezone.utc) - moment).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    # Short, like the website (the user's wish 12-08): "32 mins ago", "2h ago".
    if minutes < 60:
        return f"{minutes} min{'' if minutes == 1 else 's'} ago"
    hours = round(minutes / 60)
    if hours < 48:
        return f"{hours}h ago"
    return f"{round(hours / 24)} days ago"


# Long country names the list writes short, like the website (the user's wish 12-08); the tip keeps the full name.
SHORT_COUNTRIES = {
    "united states": "USA",
    "united states of america": "USA",
    "united kingdom": "UK",
    "australia": "AUS",
    "united arab emirates": "U Arab",
}


def short_country(country: str) -> str:
    return SHORT_COUNTRIES.get(country.strip().lower(), country)


# An important job's line (the website's amber), easy to see.
IMPORTANT_BG = QColor(245, 158, 11, 60)


def _users_combo(state: AppState, on_change, chosen: str = "", on_filled=None) -> QComboBox:
    """The Upwork Admin's "All users / one user" picker (filled from the server). `chosen`: the user to show once
    it is filled (a kept choice), then `on_filled()`."""
    combo = QComboBox()
    combo.addItem("All users", "")
    combo.currentIndexChanged.connect(lambda _i: on_change())

    def fill(rows):
        combo.blockSignals(True)
        for u in rows or []:
            combo.addItem(u.get("name") or u.get("email", ""), u.get("id"))
        if chosen:
            combo.setCurrentIndex(max(0, combo.findData(chosen)))
        combo.blockSignals(False)
        if on_filled:
            on_filled()

    tasks.run(lambda: state.api.request("GET", "/api/upwork/users"), fill, lambda _e: None, owner=combo)
    return combo


# ============================================================================ charts
class DayBars(QWidget):
    """Jobs saved per day: one bar a day, a date under every few."""

    def __init__(self):
        super().__init__()
        self.rows: list[dict] = []
        self.setMinimumHeight(200)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_rows(self, rows: list[dict]) -> None:
        self.rows = list(rows or [])
        self.setToolTip("\n".join(f"{r['date']}: {r['count']}" for r in self.rows[-14:]))
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self.rows:
            return
        c = theme.colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        left, bottom, top = 28, 22, 8
        peak = max(1, max(r["count"] for r in self.rows))
        n = len(self.rows)
        slot = (w - left - 4) / n
        bar = max(2.0, min(22.0, slot * 0.7))
        font = QFont(self.font())
        font.setPointSizeF(max(7.0, font.pointSizeF() - 1))
        p.setFont(font)
        p.setPen(QColor(c["border"]))
        p.drawLine(left, h - bottom, w - 4, h - bottom)
        p.setPen(QColor(c["muted"]))
        p.drawText(QRectF(0, top - 6, left - 4, 14), Qt.AlignRight | Qt.AlignVCenter, str(peak))
        p.drawText(QRectF(0, h - bottom - 8, left - 4, 14), Qt.AlignRight | Qt.AlignVCenter, "0")
        step = max(1, round(n / 8))
        for i, row in enumerate(self.rows):
            x = left + i * slot + (slot - bar) / 2
            height = (h - bottom - top) * row["count"] / peak
            if row["count"]:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(c["accent"]))
                p.drawRoundedRect(QRectF(x, h - bottom - height, bar, height), 3, 3)
            if i % step == 0 or i == n - 1:
                p.setPen(QColor(c["muted"]))
                day = row["date"][5:].replace("-", "/")
                p.drawText(QRectF(x - 20, h - bottom + 3, bar + 40, 16), Qt.AlignHCenter | Qt.AlignTop, day)
        p.end()


class BarList(QWidget):
    """Named counts as horizontal bars (top skills, countries, proposals)."""

    ROW = 24

    def __init__(self):
        super().__init__()
        self.rows: list[dict] = []
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_rows(self, rows: list[dict]) -> None:
        self.rows = list(rows or [])
        self.setFixedHeight(max(self.ROW, len(self.rows) * self.ROW))
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = theme.colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.rows:
            p.setPen(QColor(c["muted"]))
            p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter, "Nothing yet.")
            p.end()
            return
        w = self.width()
        name_w = min(150, int(w * 0.42))
        peak = max(1, max(r["count"] for r in self.rows))
        for i, row in enumerate(self.rows):
            y = i * self.ROW
            p.setPen(QColor(c["text"]))
            name = p.fontMetrics().elidedText(str(row["name"]), Qt.ElideRight, name_w - 8)
            p.drawText(QRectF(0, y, name_w - 8, self.ROW), Qt.AlignLeft | Qt.AlignVCenter, name)
            room = w - name_w - 40
            length = max(2.0, room * row["count"] / peak)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c["accent"]))
            p.drawRoundedRect(QRectF(name_w, y + 6, length, self.ROW - 12), 3, 3)
            p.setPen(QColor(c["muted"]))
            p.drawText(QRectF(name_w + length + 6, y, 40, self.ROW), Qt.AlignLeft | Qt.AlignVCenter, str(row["count"]))
        p.end()


# ============================================================================ dashboard
class UpworkDashboardPage(_Page):
    def __init__(self, state: AppState):
        admin = state.session.is_upwork_admin
        super().__init__(state, "Dashboard",
                         "The jobs every user saved with the betaU extension." if admin
                         else "The jobs you saved with the betaU extension.")
        self.days = QComboBox()
        for days in (7, 30, 90):
            self.days.addItem(f"Last {days} days", days)
        self.days.setCurrentIndex(1)
        self.days.currentIndexChanged.connect(lambda _i: self.reload())
        self.user = _users_combo(state, self.reload) if admin else None
        if self.user:
            self.head.insertWidget(1, self.user, 0, Qt.AlignTop)
        self.head.insertWidget(1, self.days, 0, Qt.AlignTop)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        body = QWidget()
        body.setObjectName("Page")
        grid = QVBoxLayout(body)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(14)
        scroll.setWidget(body)
        self.lay.addWidget(scroll, 1)

        kpis = QHBoxLayout()
        kpis.setSpacing(12)
        self.kpi = {}
        for key, title in (("today", "Today"), ("last7", "Last 7 days"), ("last30", "Last 30 days"), ("all", "All jobs")):
            card, value, note = stat_card(title)
            self.kpi[key] = (value, note)
            kpis.addWidget(card)
        grid.addLayout(kpis)

        self.empty = Card()
        self.empty.body.addWidget(label("No jobs yet", "SectionTitle"))
        self.empty.body.addWidget(label(
            "Install the betaU extension in Chrome and paste the token your Upwork Admin gives you. Then open a job on Upwork and click "
            "“Save to romva”, or open a search page and click “Watch this page” in the betaU popup.", "Muted", wrap=True))
        grid.addWidget(self.empty)

        self.details = QWidget()
        dl = QVBoxLayout(self.details)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(14)
        grid.addWidget(self.details)

        per_day = Card("Jobs saved per day")
        self.day_bars = DayBars()
        per_day.body.addWidget(self.day_bars)
        dl.addWidget(per_day)

        row = QHBoxLayout()
        row.setSpacing(14)
        pay = Card("Pay")
        self.pay_text = label("", "", wrap=True)
        pay.body.addWidget(self.pay_text)
        pay.body.addWidget(label("Experience level", "Muted"))
        self.levels = BarList()
        pay.body.addWidget(self.levels)
        pay.body.addStretch(1)
        clients = Card("Clients")
        self.client_text = label("", "", wrap=True)
        clients.body.addWidget(self.client_text)
        clients.body.addWidget(label("Top client countries", "Muted"))
        self.countries = BarList()
        clients.body.addWidget(self.countries)
        clients.body.addStretch(1)
        row.addWidget(pay, 1)
        row.addWidget(clients, 1)
        dl.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(14)
        skills = Card("Top skills")
        self.skills = BarList()
        skills.body.addWidget(self.skills)
        skills.body.addStretch(1)
        proposals = Card("Proposals when saved")
        self.proposals = BarList()
        proposals.body.addWidget(self.proposals)
        proposals.body.addStretch(1)
        status = Card("Status")
        sgrid = QGridLayout()
        sgrid.setSpacing(8)
        self.status_values = {}
        for i, (key, name) in enumerate(STATUSES):
            box = QVBoxLayout()
            box.addWidget(label(name, "Muted"))
            value = label("0", "Big")
            box.addWidget(value)
            self.status_values[key] = value
            sgrid.addLayout(box, i // 2, i % 2)
        status.body.addLayout(sgrid)
        status.body.addStretch(1)
        for card in (skills, proposals, status):
            row2.addWidget(card, 1)
        dl.addLayout(row2)

        self.users_card = Card("Users")
        self.users_table = _table(["User", "Today", "Last 7 days", "All"])
        self.users_table.setMinimumHeight(220)
        self.users_table.doubleClicked.connect(self._pick_user)
        self.users_card.body.addWidget(_boxed(self.users_table))
        dl.addWidget(self.users_card)
        grid.addStretch(1)

        self._timer = QTimer(self)
        self._timer.setInterval(60_000)
        self._timer.timeout.connect(lambda: self.isVisible() and self.reload())
        self._timer.start()
        # New jobs from betaU change the numbers at once; the minute's check stays as a backup.
        live = live_jobs(state)
        live.events.connect(lambda _events: self.isVisible() and self.reload())
        live.reopened.connect(lambda: self.isVisible() and self.reload())

    def reload(self) -> None:
        self.set_error("")
        params = {"days": self.days.currentData(), "tz": _tz()}
        if self.user and self.user.currentData():
            params["userId"] = self.user.currentData()
        tasks.run(lambda: self.state.api.request("GET", "/api/upwork/dashboard", params=params), self._show,
                  self.failed, owner=self)

    def _show(self, d: dict) -> None:
        self.state.mark_online()
        totals = d.get("totals") or {}
        for key, (value, _note) in self.kpi.items():
            value.setText(str(totals.get(key, 0)))
        has_jobs = bool(totals.get("all"))
        self.empty.setVisible(not has_jobs)
        self.details.setVisible(has_jobs)
        if not has_jobs:
            return
        self.day_bars.set_rows(d.get("perDay") or [])
        pay = d.get("pay") or {}
        self.pay_text.setText(f"<b>{pay.get('hourly', 0)}</b> hourly jobs, average {_money(pay.get('avgHourly'), True)}/hr"
                              f"<br><b>{pay.get('fixed', 0)}</b> fixed-price jobs, average {_money(pay.get('avgFixed'))}")
        self.levels.set_rows(d.get("experience") or [])
        cl = d.get("clients") or {}
        known = int(cl.get("verified", 0)) + int(cl.get("unverified", 0))
        share = f"{round(cl.get('verified', 0) * 100 / known)}%" if known else "—"
        self.client_text.setText(f"Payment verified: <b>{share}</b> ({cl.get('verified', 0)} of {known} known)"
                                 f"<br>Average spent on Upwork: <b>{_short_money(cl.get('avgSpent'))}</b>")
        self.countries.set_rows(cl.get("topCountries") or [])
        self.skills.set_rows(d.get("topSkills") or [])
        self.proposals.set_rows(d.get("proposals") or [])
        for key, value in self.status_values.items():
            value.setText(str((d.get("statuses") or {}).get(key, 0)))
        per_user = d.get("perUser") or []
        self.users_card.setVisible(bool(per_user))
        t = self.users_table
        t.setRowCount(len(per_user))
        for r, u in enumerate(per_user):
            t.setItem(r, 0, _item(u.get("name") or u.get("email", ""), u.get("id")))
            t.setItem(r, 1, _item(str(u.get("today", 0))))
            t.setItem(r, 2, _item(str(u.get("last7", 0))))
            t.setItem(r, 3, _item(str(u.get("total", 0))))

    def _pick_user(self, index) -> None:
        if not self.user:
            return
        uid = self.users_table.item(index.row(), 0).data(Qt.UserRole)
        i = self.user.findData(uid)
        if i >= 0:
            self.user.setCurrentIndex(i)


# ============================================================================ live
class LiveJobs(QObject):
    """
    The server's live Upwork jobs, read in a background thread (`Api.watch_upwork_jobs`): `events` carries each
    batch of changes ({kind: new|updated|trashed|restored|deleted, id, userId}) to the pages, on the UI thread;
    `reopened` says the connection dropped and is back (read what was missed). One per sign-in.
    """

    events = Signal(list)
    reopened = Signal()

    def __init__(self, state: AppState):
        super().__init__(state)
        self.state = state
        self._stop = threading.Event()
        state.signed_out.connect(lambda _reason: self._stop.set())
        threading.Thread(target=self._run, name="upwork-live", daemon=True).start()

    def _run(self) -> None:
        try:
            self.state.api.watch_upwork_jobs(
                lambda events: self.events.emit(list(events)),
                lambda again: self.reopened.emit() if again else None,
                self._stop,
            )
        except RuntimeError:
            # The window closed while the thread was still reading: nothing left to tell.
            pass


def live_jobs(state: AppState) -> LiveJobs:
    """The sign-in's one live connection, shared by the Dashboard and Jobs."""
    live = getattr(state, "_upwork_live", None)
    if live is None:
        live = LiveJobs(state)
        state._upwork_live = live
    return live


FRESH_MS = 6000


# ============================================================================ jobs
def _reach_cell(job: dict) -> QLabel:
    """Contact: LinkedIn, email and phone, green when known, as on romva (the number itself only in the tip)."""
    reach = job.get("reach") or {}
    colors = theme.colors()

    def mark(key: str, text: str) -> str:
        color = colors["ok"] if reach.get(key) else colors["faint"]
        return f"<span style='color:{color}'>{text}</span>"

    html = " ".join((mark("linkedin", "<b>in</b>"), mark("email", "✉"), mark("phone", "☎")))
    cell = QLabel(html)
    cell.setTextFormat(Qt.RichText)
    cell.setContentsMargins(6, 0, 6, 0)
    # Clicks and hovering go through to the row (select, double-click for Details; the item's tip: _reach_tip).
    cell.setAttribute(Qt.WA_TransparentForMouseEvents)
    return cell


def _reach_tip(job: dict) -> str:
    """The contact cell's hover tip: the LinkedIn, email and phone number, only shown on hover."""
    reach = job.get("reach") or {}
    finding = (job.get("linkedin") or {}).get("status") == "finding" or (job.get("contact") or {}).get("status") == "finding"
    who = f" ({reach['person']})" if reach.get("person") else ""
    missing = "finding…" if finding else "not found yet"
    lines = [f"LinkedIn{who}: {reach.get('linkedin') or missing}"]
    # Every email and phone found (5 each at most), one per line.
    for key, many, name in (("email", "emails", "Email"), ("phone", "phones", "Phone")):
        values = [v for v in (reach.get(many) or []) if v] or ([reach[key]] if reach.get(key) else [])
        if len(values) > 1:
            lines.append(f"{name}{who}:\n  " + "\n  ".join(values))
        else:
            lines.append(f"{name}{who}: {values[0] if values else missing}")
    return "\n".join(lines) + "\n\nFind people and contact info on romva (the job's page)."


# The headers that sort, and the server's sort for each (Saved = the order saved; in the Trash, Deleted /
# Removed for good = the Trash's order). Each starts its own way: names A-Z, the rest newest / most first.
HEAD_SORTS = {"Job": "title", "Budget": "budget", "Client": "client", "Country": "country", "City": "city",
              "Company": "company", "Spent": "spent", "Contact": "contact", "Posted": "posted", "Saved": "newest",
              "By": "savedBy"}
SORT_START = {"newest": "desc", "budget": "desc", "spent": "desc", "contact": "desc", "posted": "desc",
              "hours": "desc", "period": "desc", "review": "desc"}


class UpworkJobsPage(_Page):
    def __init__(self, state: AppState):
        self.admin = state.session.is_upwork_admin
        super().__init__(state, "Jobs",
                         "Every user's jobs." if self.admin else "The jobs you saved with betaU.")
        self.jobs: list[dict] = []
        self.page = 1
        self.total = 0
        self.trash = False
        self.trash_days = 10
        # Jobs | Trash: deleted jobs wait in the Trash for 10 days, then the server removes them for good.
        self.view = Segmented([("jobs", "Jobs"), ("trash", "Trash")], "jobs")
        self.view.changed.connect(self._set_view)
        self.head.insertWidget(1, self.view, 0, Qt.AlignTop)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search job, client, proposal, email name or title")
        self.search.setClearButtonEnabled(True)
        self._typing = QTimer(self)
        self._typing.setSingleShot(True)
        self._typing.setInterval(400)
        self._typing.timeout.connect(self._first_page)
        self.search.textChanged.connect(lambda _t: self._typing.start())
        bar.addWidget(self.search, 2)
        self.status = self._combo([("", "Any status")] + STATUSES)
        self.pay = self._combo([("", "Hourly or fixed"), ("hourly", "Hourly"), ("fixed", "Fixed price")])
        self.verified = self._combo([("", "Any client"), ("true", "Payment verified"), ("false", "Not verified")])
        self.sort = self._combo([("newest", "Newest saved"), ("oldest", "Oldest saved"), ("posted", "Newest posted"),
                                 ("budget", "Highest pay"), ("spent", "Client spent most"), ("title", "Job title A–Z"),
                                 ("client", "Client A–Z"), ("country", "Country A–Z"), ("city", "City A–Z"),
                                 ("company", "Company A–Z"), ("hours", "Most hours / week"),
                                 ("period", "Longest period"), ("review", "Best client review"),
                                 ("contact", "Most contact info"), ("joined", "Oldest client"),
                                 ("savedBy", "Saved by A–Z"), ("removed", "Removed soonest (Trash)")])
        # A header clicked once more: the other way round, for that sort only.
        self.sort_dir: tuple[str, str] | None = None
        for combo in (self.status, self.pay, self.verified, self.sort):
            bar.addWidget(combo)
        # As it was left on this computer (per account): Jobs / Trash, search, filters, sort, page, scroll, User box.
        kept = config.kept("upwork_jobs", state.account_key)
        # The admin's kept user, used until the User box is filled from the server.
        self._pending_user = str(kept.get("user") or "") if self.admin else ""
        self.user = _users_combo(state, self._first_page, self._pending_user, self._users_filled) if self.admin else None
        if self.user:
            bar.addWidget(self.user)
        self.lay.addLayout(bar)

        # Live: new jobs from betaU. At the top of page 1 with no search or filter they appear there at once;
        # anywhere else this button says how many came in, and shows them.
        self._fresh: set[str] = set()
        # The jobs marked important on this page: their line is amber.
        self._important: set[str] = set()
        self._waiting: list[str] = []
        # It floats over the table's top (placed with the table, below): shown or gone, nothing moves.
        self.new_btn = button("", "Primary", self._show_waiting, "Go to the top of Jobs and show the new jobs")
        self.new_btn.hide()
        # The next page, read once this one is on screen: (query, data, when). Next shows it at once.
        self._ahead: tuple[tuple, dict, float] | None = None
        self._use_ahead = False
        live = live_jobs(state)
        live.events.connect(self._live)
        live.reopened.connect(lambda: self._loaded_once and self.reload())

        headers = ["Job", "Budget", "Client", "Country", "City", "Company", "Spent", "Contact", "Proposals", "Posted",
                   "Saved", "Status"]
        if self.admin:
            headers.insert(headers.index("Status"), "By")
        self.headers = headers
        # Each column's place, by name (the admin's list has one more).
        self.col = {name: i for i, name in enumerate(headers)}
        self.table = _table(headers)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.horizontalHeader().setStretchLastSection(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, len(headers)):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        # A click on a header sorts by it (the server sorts: the list comes in pages); again, the other way round.
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self._sort_clicked)
        self.table.doubleClicked.connect(lambda _i: self._details())
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table_box = _boxed(self.table)
        self.lay.addWidget(self.table_box, 1)
        self.new_btn.setParent(self.table_box)
        self.new_btn.hide()
        self.table_box.installEventFilter(self)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.open_btn = button("Open on Upwork", "", self._open)
        self.details_btn = button("Details…", "", self._details)
        self.copy_btn = button("Copy job", "", self._copy, "Copy the title, the pay (hourly rate or fixed price), the whole description and the skills")
        # Like Vollna's eye: a read job fades in the list; once more makes it unread again.
        self.read_btn = button("Mark read", "", self._toggle_read)
        # Important: the line shows amber (each user marks their own copy); once more takes the mark off.
        self.important_btn = button("Mark important", "", self._toggle_important)
        self.restore_btn = button("Put back", "", self._restore, "Out of the Trash, back into Jobs")
        self.delete_btn = button("Delete", "", self._delete, "To the Trash: removed for good after 10 days")
        for btn in (self.open_btn, self.details_btn, self.copy_btn, self.read_btn, self.important_btn, self.restore_btn,
                    self.delete_btn):
            actions.addWidget(btn)
        actions.addStretch(1)
        self.count = label("", "Muted")
        actions.addWidget(self.count)
        self.prev_btn = button("‹ Previous", "", lambda: self._go_page(self.page - 1))
        self.next_btn = button("Next ›", "", lambda: self._go_page(self.page + 1))
        actions.addWidget(self.prev_btn)
        actions.addWidget(self.next_btn)
        self.lay.addLayout(actions)
        self._selection()

        self._scroll_back = 0
        self._restore_kept(kept)
        # The scroll is kept a moment after it stops.
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setSingleShot(True)
        self._scroll_timer.setInterval(300)
        self._scroll_timer.timeout.connect(self._keep)
        self.table.verticalScrollBar().valueChanged.connect(lambda _v: self._scroll_timer.start())

    # -------------------------------------------------------------- kept
    def _restore_kept(self, kept: dict) -> None:
        if kept.get("view") == "trash":
            self.trash = True
            self.view.set_current("trash")
        self.search.blockSignals(True)
        self.search.setText(str(kept.get("search") or ""))
        self.search.blockSignals(False)
        for name, combo in (("status", self.status), ("pay", self.pay), ("verified", self.verified),
                            ("sort", self.sort)):
            i = combo.findData(kept.get(name))
            if i >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(i)
                combo.blockSignals(False)
        way = kept.get("dir")
        if isinstance(way, list) and len(way) == 2 and way[0] == self.sort.currentData() and way[1] in ("asc", "desc"):
            self.sort_dir = (way[0], way[1])
        page = kept.get("page")
        if isinstance(page, int) and page >= 1:
            self.page = page
        scroll = kept.get("scroll")
        self._scroll_back = scroll if isinstance(scroll, int) and scroll > 0 else 0

    def _keep(self) -> None:
        config.set_kept("upwork_jobs", self.state.account_key, {
            "view": "trash" if self.trash else "jobs", "search": self.search.text(),
            "status": self.status.currentData(), "pay": self.pay.currentData(),
            "verified": self.verified.currentData(), "sort": self.sort.currentData(),
            "dir": list(self.sort_dir) if self.sort_dir else None, "user": self._user_id(), "page": self.page,
            "scroll": self._scroll_back or self.table.verticalScrollBar().value(),
        })

    def _user_id(self) -> str:
        """The admin's User box: whose jobs ("" everyone's); the kept one until the box is filled."""
        if not self.user:
            return ""
        return self.user.currentData() or self._pending_user

    def _users_filled(self) -> None:
        missing = self._pending_user and not self.user.currentData()
        self._pending_user = ""
        if missing and self._loaded_once:
            # The kept user is not on the list any more: everyone's jobs.
            self._first_page()

    def _combo(self, options: list[tuple[str, str]]) -> QComboBox:
        combo = QComboBox()
        for value, text in options:
            combo.addItem(text, value)
        combo.currentIndexChanged.connect(lambda _i: self._first_page())
        return combo

    def _first_page(self) -> None:
        self.page = 1
        self.reload()

    # -------------------------------------------------------------- live
    def _at_top(self) -> bool:
        """Page 1 of Jobs, newest first, with no search or filter: where a new job shows up by itself."""
        filters = [self.status, self.pay, self.verified]
        return (self.page == 1 and not self.trash and not self.search.text().strip()
                and self.sort.currentData() == "newest" and self._sort_way() == "desc"
                and not any(c.currentData() for c in filters) and not self._user_id())

    def _place_new_btn(self) -> None:
        """The "new jobs" button: centred over the table, just under its header."""
        b = self.new_btn
        b.adjustSize()
        b.move(max(0, (self.table_box.width() - b.width()) // 2), self.table.horizontalHeader().height() + 10)
        b.raise_()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is getattr(self, "table_box", None) and event.type() == QEvent.Resize:
            self._place_new_btn()
        return super().eventFilter(obj, event)

    def _live(self, events: list) -> None:
        if not self._loaded_once:
            return
        # Any change: the page read ahead may be out of date.
        self._ahead = None
        fresh = [str(e.get("id")) for e in events if e.get("kind") == "new" and e.get("id")]
        if fresh and not self._at_top():
            self._waiting = list(dict.fromkeys(self._waiting + fresh))
            n = len(self._waiting)
            self.new_btn.setText(f"↑  {n} new job{'s' if n != 1 else ''} · Show")
            self.new_btn.show()
            self._place_new_btn()
            if len(fresh) == len(events):
                return  # The list is left alone.
        else:
            self._fresh.update(fresh)
        # Changed by another user who has the same job (the card and the status are shared): its line lights up.
        me = (self.state.session.user or {}).get("id")
        self._fresh.update(str(e["id"]) for e in events
                           if e.get("kind") == "updated" and e.get("id") and e.get("by") and e.get("by") != me)
        # Read the rows again in place (the ticked rows stay ticked).
        self.reload()

    def _show_waiting(self) -> None:
        self._fresh.update(self._waiting)
        self._waiting = []
        self.new_btn.hide()
        for combo in [self.status, self.pay, self.verified, self.sort] + ([self.user] if self.user else []):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self._pending_user = ""
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        if self.trash:
            self.view.set_current("jobs")
            self.trash = False
            self._set_view("jobs")
            return
        self._first_page()

    def _paint_fresh(self) -> None:
        """New jobs stand out for a few seconds."""
        glow = QBrush(QColor(theme.colors().get("accent_soft", "#E7E9FC")))
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            jid = item.data(Qt.UserRole) if item else None
            on = jid in self._fresh
            for col in range(self.table.columnCount()):
                cell = self.table.item(r, col)
                if cell is not None:
                    cell.setBackground(glow if on else self._row_bg(jid))
        if self._fresh:
            shown = set(self._fresh)

            def fade() -> None:
                self._fresh -= shown
                self._paint_fresh_off(shown)

            QTimer.singleShot(FRESH_MS, fade)

    def _paint_fresh_off(self, ids: set[str]) -> None:
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item and item.data(Qt.UserRole) in ids:
                for col in range(self.table.columnCount()):
                    cell = self.table.item(r, col)
                    if cell is not None:
                        cell.setBackground(self._row_bg(item.data(Qt.UserRole)))

    def _row_bg(self, jid: str | None) -> QBrush:
        """A line's own background: amber when the job is marked important, else none."""
        return QBrush(IMPORTANT_BG) if jid in self._important else QBrush()

    def _set_view(self, view: str) -> None:
        self.trash = view == "trash"
        self._first_page()

    def _sort_key_at(self, index: int) -> str | None:
        name = self.headers[index] if 0 <= index < len(self.headers) else ""
        if name in ("Saved", "Status") and self.trash:
            return "removed"
        return HEAD_SORTS.get(name)

    def _sort_way(self) -> str:
        key = self.sort.currentData()
        if self.sort_dir and self.sort_dir[0] == key:
            return self.sort_dir[1]
        return SORT_START.get(key, "asc")

    def _sort_clicked(self, index: int) -> None:
        key = self._sort_key_at(index)
        if not key:
            return
        if key == self.sort.currentData():
            self.sort_dir = (key, "desc" if self._sort_way() == "asc" else "asc")
            self._first_page()
            return
        self.sort_dir = None
        i = self.sort.findData(key)
        if i >= 0:
            self.sort.setCurrentIndex(i)  # reloads

    def _paint_headers(self) -> None:
        labels = list(self.headers)
        labels[self.col["Saved"]] = "Deleted" if self.trash else "Saved"
        labels[-1] = "Removed for good" if self.trash else "Status"
        current = self.sort.currentData()
        for i in range(len(labels)):
            key = self._sort_key_at(i)
            if key and key == current:
                labels[i] += "  ↑" if self._sort_way() == "asc" else "  ↓"
        self.table.setHorizontalHeaderLabels(labels)

    def _go_page(self, page: int) -> None:
        last = max(1, (self.total + PAGE_SIZE - 1) // PAGE_SIZE)
        self.page = min(max(1, page), last)
        self._use_ahead = True
        self.reload()

    def reload(self) -> None:
        self.set_error("")
        self._paint_headers()
        params = self._params(self.page)
        self._keep()
        # Next / Previous to the page read ahead (half a minute old at most): shown at once, no wait.
        ahead, self._ahead = self._ahead, None
        use, self._use_ahead = self._use_ahead, False
        if use and ahead and ahead[0] == _query_key(params) and time.monotonic() - ahead[2] < AHEAD_S:
            self._show(ahead[1])
            return
        tasks.run(lambda: self.state.api.request("GET", "/api/upwork/jobs", params=params), self._show, self.failed,
                  owner=self)

    def _read_ahead(self) -> None:
        """The next page, read quietly once this one is on screen."""
        last = max(1, (self.total + PAGE_SIZE - 1) // PAGE_SIZE)
        if self.page >= last:
            return
        params = self._params(self.page + 1)
        key = _query_key(params)

        def keep(data: dict) -> None:
            # Still the next page of what is on screen (not another search, filter or page by now).
            if _query_key(self._params(self.page + 1)) == key:
                self._ahead = (key, data, time.monotonic())

        tasks.run(lambda: self.state.api.request("GET", "/api/upwork/jobs", params=params), keep, lambda _e: None,
                  owner=self)

    def _params(self, page: int) -> dict:
        params = {"page": page, "pageSize": PAGE_SIZE, "sort": self.sort.currentData(), "tz": _tz()}
        if self.sort_dir and self.sort_dir[0] == params["sort"]:
            params["dir"] = self.sort_dir[1]
        if self.search.text().strip():
            params["q"] = self.search.text().strip()
        for key, combo in (("status", self.status), ("payType", self.pay), ("verified", self.verified)):
            if combo.currentData():
                params[key] = combo.currentData()
        if self._user_id():
            params["userId"] = self._user_id()
        if self.trash:
            params["trash"] = "true"
        return params

    def _show(self, data: dict) -> None:
        self.state.mark_online()
        # The ticked rows stay ticked when the list is read again (live changes, Refresh).
        keep = {j.get("id") for j in self._chosen()} if self.jobs else set()
        self.jobs = list(data.get("items") or [])
        self._important = {j.get("id") for j in self.jobs if j.get("importantAt")}
        self.total = int(data.get("total") or 0)
        last = max(1, (self.total + PAGE_SIZE - 1) // PAGE_SIZE)
        if self.page > last:
            # Fewer pages than when it was left: the last one.
            self.page = last
            self.reload()
            return
        self.trash_days = int(data.get("trashDays") or 10)
        trash_count = int(data.get("trashCount") or 0)
        self.view.buttons["trash"].setText(f"Trash ({trash_count})" if trash_count else "Trash")
        t = self.table
        t.setRowCount(len(self.jobs))
        col = self.col
        red = QBrush(QColor("#EF4444" if _dark() else "#DC2626"))
        for r, j in enumerate(self.jobs):
            c = j.get("client") or {}
            skills = ", ".join((j.get("skills") or [])[:5])
            # Important: a flag before the title, and the line amber (below, with _paint_fresh).
            flag = "⚑ " if j.get("importantAt") else ""
            # Ready, or when its email goes (12-23). Only shown, never a status.
            ready = ready_text(j)
            t.setItem(r, 0, _item(flag + j.get("title", "") + (f"  {ready}" if ready else ""), j.get("id")))
            t.item(r, 0).setToolTip(f"{j.get('title', '')}\n{skills}\n\n{j.get('snippet') or ''}"
                                    + (f"\n\n{ready}: its email waits in the send queue" if ready.startswith("✉ Queued")
                                       else "\n\nIts email is being sent" if j.get("outgoing")
                                       else "\n\nReady: proposal cards 2, 3 and 4 are done" if ready == "✓ Ready" else ""))
            pay = _item(short_pay(j))
            pay.setToolTip(pay_label(j))
            if j.get("hourlyMin") is not None or j.get("hourlyMax") is not None or j.get("fixedBudget") is not None:
                pay.setForeground(red)
                font = pay.font()
                font.setBold(True)
                pay.setFont(font)
            t.setItem(r, col["Budget"], pay)
            # The client's name only, no role (user, 12-05: the Job Title gets the room); every person with a role in the tip.
            person = client_person(j)
            who = c.get("name") or (person or {}).get("name")
            name = _item(who or "—", muted=not who)
            people = [" · ".join(x for x in (p.get("name"), company_role(p) or ("Job poster" if p.get("role") == "poster" else None)) if x)
                      for p in (j.get("people") or [])]
            name.setToolTip("\n".join([_client_label(c) or ""] + (["", "People:"] + people if people else [])).strip())
            t.setItem(r, col["Client"], name)
            t.setItem(r, col["Country"], _item(short_country(c.get("country") or "") or "—", muted=not c.get("country")))
            if c.get("country"):
                t.item(r, col["Country"]).setToolTip(c["country"])
            t.setItem(r, col["City"], _item(c.get("city") or "—", muted=not c.get("city")))
            main, more, kind = company_info(c)
            company = _item(main, muted=kind == "none")
            why = (main if kind == "named" else "The job says nothing about a company" if main == "Individual"
                   else "Upwork does not name this client's company, and neither does the job")
            company.setToolTip(" · ".join(x for x in (why, more) if x))
            if kind == "named":
                # Only a company's name stands out: violet and bold, like the website's box.
                company.setForeground(QBrush(QColor("#A78BFA" if _dark() else "#6D28D9")))
                font = company.font()
                font.setBold(True)
                company.setFont(font)
            t.setItem(r, col["Company"], company)
            spent = (("✓ " if c.get("paymentVerified") else "") + _short_money(c.get("spent")))
            t.setItem(r, col["Spent"], _item(spent, muted=not c.get("paymentVerified")))
            t.item(r, col["Spent"]).setToolTip("Payment verified" if c.get("paymentVerified") else "Payment not verified")
            t.setItem(r, col["Contact"], _item(""))
            # The cell lets the mouse through, so the hover tip is the item's.
            t.item(r, col["Contact"]).setToolTip(_reach_tip(j))
            t.setCellWidget(r, col["Contact"], _reach_cell(j))
            t.setItem(r, col["Proposals"], _item(j.get("proposals") or "—"))
            t.setItem(r, col["Posted"], _item(_ago(j.get("postedAt")), muted=True))
            t.setItem(r, col["Saved"], _item(_ago(j.get("deletedAt") if self.trash else j.get("createdAt")), muted=True))
            if self.admin:
                t.setItem(r, col["By"], _item((j.get("scrapedBy") or {}).get("name", ""), muted=True))
            last_col = col["Status"]
            if self.trash:
                t.removeCellWidget(r, last_col)
                t.setItem(r, last_col, _item(_when(j.get("purgeAt"), with_time=False)))
            else:
                t.setItem(r, last_col, _item(""))
                t.setCellWidget(r, last_col, self._status_combo(j))
            if j.get("readAt"):
                self._fade_row(r)
        last = max(1, (self.total + PAGE_SIZE - 1) // PAGE_SIZE)
        start = (self.page - 1) * PAGE_SIZE + 1 if self.total else 0
        self.count.setText(f"{start}–{start + len(self.jobs) - 1 if self.jobs else 0} of {self.total}")
        self.prev_btn.setEnabled(self.page > 1)
        self.next_btn.setEnabled(self.page < last)
        if keep:
            mode = self.table.selectionMode()
            self.table.setSelectionMode(QAbstractItemView.MultiSelection)
            for r, j in enumerate(self.jobs):
                if j.get("id") in keep:
                    self.table.selectRow(r)
            self.table.setSelectionMode(mode)
        if self._at_top() and self._waiting:
            self._fresh.update(self._waiting)
            self._waiting = []
            self.new_btn.hide()
        self._paint_fresh()
        self._selection()
        if self._scroll_back:
            # Opened again: the list scrolled where it was.
            top, self._scroll_back = self._scroll_back, 0
            QTimer.singleShot(0, lambda: self.table.verticalScrollBar().setValue(top))
        self._read_ahead()

    def _fade_row(self, r: int) -> None:
        """A read job, like Vollna's: the whole line greyed out (the status box stays as it is)."""
        faint = QBrush(QColor(theme.colors()["faint"]))
        for col in range(self.table.columnCount()):
            if col == self.col["Status"]:
                continue
            cell = self.table.item(r, col)
            if cell is not None:
                cell.setForeground(faint)
        widget = self.table.cellWidget(r, self.col["Contact"])
        if widget is not None:
            effect = QGraphicsOpacityEffect(widget)
            effect.setOpacity(0.4)
            widget.setGraphicsEffect(effect)

    def _toggle_read(self) -> None:
        """Read (faded) or unread again: unread when every chosen job is read already."""
        chosen = self._chosen()
        if not chosen:
            return
        read = not all(j.get("readAt") for j in chosen)
        self._mark_read([j["id"] for j in chosen], read)

    def _toggle_important(self) -> None:
        """Important (amber line) or not any more: unmarked when every chosen job is important already."""
        chosen = self._chosen()
        if not chosen:
            return
        important = not all(j.get("importantAt") for j in chosen)
        ids = [j["id"] for j in chosen]

        def send():
            for jid in ids:
                self.state.api.request("PATCH", f"/api/upwork/jobs/{jid}", json_body={"important": important})

        tasks.run(send, lambda _r: (self.state.mark_online(), self.reload()),
                  lambda e: QMessageBox.warning(self, "Important", _message(e)), owner=self)

    def _mark_read(self, ids: list[str], read: bool) -> None:
        def send():
            for jid in ids:
                self.state.api.request("PATCH", f"/api/upwork/jobs/{jid}", json_body={"read": read})

        tasks.run(send, lambda _r: (self.state.mark_online(), self.reload()),
                  lambda e: QMessageBox.warning(self, "Read", _message(e)), owner=self)

    def _copy(self) -> None:
        """Copy job: the list has only the start of the description, so the whole job is read first."""
        chosen = self._chosen()
        if len(chosen) != 1:
            return
        jid = chosen[0]["id"]
        tasks.run(lambda: self.state.api.request("GET", f"/api/upwork/jobs/{jid}"),
                  lambda j: (QGuiApplication.clipboard().setText(job_copy_text(j)), self._copied()),
                  lambda e: QMessageBox.warning(self, "Copy job", _message(e)), owner=self)

    def _copied(self) -> None:
        self.copy_btn.setText("Copied ✓")
        QTimer.singleShot(1500, lambda: self.copy_btn.setText("Copy job"))

    def _status_combo(self, job: dict) -> QComboBox:
        combo = QComboBox()
        for value, text in STATUSES:
            combo.addItem(text, value)
        combo.setCurrentIndex(max(0, combo.findData(job.get("status"))))
        jid = job.get("id")
        combo.currentIndexChanged.connect(lambda _i, c=combo: self._set_status(jid, c.currentData()))
        return combo

    def _set_status(self, job_id: str, status: str) -> None:
        tasks.run(lambda: self.state.api.request("PATCH", f"/api/upwork/jobs/{job_id}", json_body={"status": status}),
                  lambda _r: self.state.mark_online(),
                  lambda e: (QMessageBox.warning(self, "Status", _message(e)), self.reload()), owner=self)

    def _chosen(self) -> list[dict]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        ids = [self.table.item(r, 0).data(Qt.UserRole) for r in rows if self.table.item(r, 0)]
        return [j for j in self.jobs if j.get("id") in ids]

    def _selection(self) -> None:
        chosen = self._chosen()
        self.open_btn.setEnabled(len(chosen) == 1)
        self.details_btn.setEnabled(len(chosen) == 1)
        self.copy_btn.setEnabled(len(chosen) == 1)
        self.read_btn.setVisible(not self.trash)
        self.read_btn.setEnabled(bool(chosen))
        self.read_btn.setText("Mark unread" if chosen and all(j.get("readAt") for j in chosen) else "Mark read")
        self.important_btn.setVisible(not self.trash)
        self.important_btn.setEnabled(bool(chosen))
        self.important_btn.setText("Unmark important" if chosen and all(j.get("importantAt") for j in chosen)
                                   else "Mark important")
        self.delete_btn.setEnabled(bool(chosen))
        many = f" {len(chosen)}" if len(chosen) > 1 else ""
        self.delete_btn.setText(f"Delete{many} for good" if self.trash else f"Delete{many}")
        self.delete_btn.setToolTip("Removed from romva now; can't be undone" if self.trash
                                   else f"To the Trash: removed for good after {self.trash_days} days")
        self.restore_btn.setVisible(self.trash)
        self.restore_btn.setEnabled(bool(chosen))
        self.restore_btn.setText(f"Put back{many}")

    def _menu(self, pos) -> None:
        if not self._chosen():
            return
        menu = QMenu(self)
        for btn in (self.open_btn, self.details_btn, self.copy_btn, self.read_btn, self.important_btn, self.restore_btn,
                    self.delete_btn):
            if btn.isHidden():
                continue
            action = menu.addAction(btn.text(), btn.click)
            action.setEnabled(btn.isEnabled())
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _open(self) -> None:
        chosen = self._chosen()
        if len(chosen) == 1 and chosen[0].get("url"):
            webbrowser.open(chosen[0]["url"])

    def _delete(self) -> None:
        chosen = self._chosen()
        if not chosen:
            return
        what = f"“{chosen[0].get('title', '')}”" if len(chosen) == 1 else f"these {len(chosen)} jobs"
        ids = [j["id"] for j in chosen]
        if self.trash:
            question = f"Delete {what} for good, now? Nothing is kept, and it can't be undone."
            if QMessageBox.question(self, "Delete", question, QMessageBox.Yes | QMessageBox.No,
                                    QMessageBox.No) != QMessageBox.Yes:
                return
            path = "/api/upwork/jobs/purge"
        else:
            # Move to Trash (can be put back) or Delete forever (skips the Trash, removed now).
            box = QMessageBox(QMessageBox.Question, "Delete",
                              f"Move {what} to the Trash? You can put {'it' if len(chosen) == 1 else 'them'} back for "
                              f"{self.trash_days} days; then {'it is' if len(chosen) == 1 else 'they are'} removed "
                              "for good.\n\nDelete forever skips the Trash: removed now, it can't be undone.", parent=self)
            to_trash = box.addButton("Move to Trash", QMessageBox.AcceptRole)
            forever = box.addButton("Delete forever", QMessageBox.DestructiveRole)
            box.addButton(QMessageBox.Cancel)
            box.setDefaultButton(to_trash)
            box.exec()
            if box.clickedButton() is to_trash:
                path = "/api/upwork/jobs/delete"
            elif box.clickedButton() is forever:
                path = "/api/upwork/jobs/delete-forever"
            else:
                return
        tasks.run(lambda: self.state.api.request("POST", path, json_body={"ids": ids}),
                  lambda _r: self.reload(), lambda e: QMessageBox.warning(self, "Delete", _message(e)), owner=self)

    def _restore(self) -> None:
        ids = [j["id"] for j in self._chosen()]
        if not ids:
            return
        tasks.run(lambda: self.state.api.request("POST", "/api/upwork/jobs/restore", json_body={"ids": ids}),
                  lambda _r: self.reload(), lambda e: QMessageBox.warning(self, "Put back", _message(e)), owner=self)

    def _details(self) -> None:
        chosen = self._chosen()
        if len(chosen) != 1:
            return
        jid = chosen[0]["id"]
        tasks.run(lambda: self.state.api.request("GET", f"/api/upwork/jobs/{jid}"), self._details_dialog,
                  lambda e: QMessageBox.warning(self, "Details", _message(e)), owner=self)

    def _details_dialog(self, j: dict) -> None:
        # Opening one's own job marks it read (the list fades it), as on the website.
        me = (self.state.session.user or {}).get("id")
        if not j.get("readAt") and not j.get("deletedAt") and (j.get("scrapedBy") or {}).get("id") == me:
            self._mark_read([j["id"]], True)
        dlg, lay = _dialog(self, j.get("title", "Upwork job"), 860)
        c = j.get("client") or {}
        lay.addWidget(label(j.get("title", ""), "SectionTitle", wrap=True))
        facts = [
            ("Pay", pay_label(j)), ("Experience", j.get("experienceLevel")), ("Duration", j.get("duration")),
            ("Hours", j.get("workload")), ("Location", j.get("locationLimit")), ("Proposals", j.get("proposals")),
            ("Interviewing", j.get("interviewing")), ("Invites sent", j.get("invitesSent")),
            ("Connects", j.get("connects")), ("Posted", _when(j.get("postedAt"))), ("Saved", _when(j.get("createdAt"))),
        ]
        client = [
            ("Name", _client_label(c)), ("Company", c.get("company")),
            ("Country", ", ".join(x for x in (c.get("city"), c.get("country")) if x)),
            ("Payment", "Verified" if c.get("paymentVerified") else
             "Not verified" if c.get("paymentVerified") is False else None),
            ("Rating", f"{c['rating']:.2f} ({c.get('reviews') or 0} reviews)" if c.get("rating") is not None else None),
            ("Spent", _short_money(c.get("spent")) if c.get("spent") is not None else None),
            ("Average rate paid", f"${c['avgHourly']:.2f}/hr" if c.get("avgHourly") is not None else None),
            ("Hours paid for", f"{c['hours']:,}" if c.get("hours") is not None else None),
            ("Hires", c.get("hires")), ("Jobs posted", c.get("jobsPosted")),
            ("Hire rate", f"{c['hireRate']}%" if c.get("hireRate") is not None else None),
            ("Industry", c.get("industry")),
            ("Company size", c.get("companySize")),
            ("Member since", c.get("memberSince")),
        ]

        def table_html(rows):
            return "<table cellspacing=4>" + "".join(
                f"<tr><td style='color:gray'>{k}</td><td>{v if v not in (None, '') else '—'}</td></tr>" for k, v in rows
            ) + "</table>"

        top = QHBoxLayout()
        left = label(table_html(facts), "", wrap=True)
        right = label("<b>Client</b>" + table_html(client), "", wrap=True)
        top.addWidget(left, 1)
        top.addWidget(right, 1)
        lay.addLayout(top)
        if j.get("skills"):
            lay.addWidget(label("Skills: " + ", ".join(j["skills"]), "Muted", wrap=True))
        text = QTextBrowser()
        text.setPlainText(j.get("description") or "No description was saved.")
        text.setMinimumHeight(220)
        lay.addWidget(text, 1)

        row = QHBoxLayout()
        status = QComboBox()
        for value, name in STATUSES:
            status.addItem(name, value)
        status.setCurrentIndex(max(0, status.findData(j.get("status"))))
        row.addWidget(label("Status", "Muted"))
        row.addWidget(status)
        # More than one person in the reviews (two on one account, or it changed hands):
        # the newest first; picking another shows and contacts that one.
        names = c.get("names") or []
        if len(names) > 1:
            person = QComboBox()
            for i, name in enumerate(names):
                person.addItem(f"{name} (newest)" if i == 0 else name, name)
            person.setCurrentIndex(max(0, person.findData(c.get("name"))))
            person.setToolTip("The reviews name more than one person. Pick the one to show and contact.")

            def pick_person(_index: int) -> None:
                name = person.currentData()
                person.setEnabled(False)
                tasks.run(
                    lambda: self.state.api.request("PUT", f"/api/upwork/jobs/{j['id']}/client-person",
                                                   json_body={"name": name}),
                    lambda _r: (person.setEnabled(True), self.reload()),
                    lambda e: (person.setEnabled(True), QMessageBox.warning(dlg, "Client's person", _message(e))),
                    owner=self)

            person.currentIndexChanged.connect(pick_person)
            row.addSpacing(16)
            row.addWidget(label("Client's person", "Muted"))
            row.addWidget(person)
        row.addStretch(1)
        lay.addLayout(row)
        notes = QPlainTextEdit(j.get("notes") or "")
        notes.setPlaceholderText("Your notes on this job")
        notes.setFixedHeight(80)
        lay.addWidget(notes)

        buttons = QDialogButtonBox()
        open_btn = buttons.addButton("Open on Upwork", QDialogButtonBox.ActionRole)
        open_btn.clicked.connect(lambda: webbrowser.open(j.get("url", "")))
        copy_btn = buttons.addButton("Copy job", QDialogButtonBox.ActionRole)
        copy_btn.setToolTip("Copy the title, the pay (hourly rate or fixed price), the whole description and the skills")

        def copy_job() -> None:
            QGuiApplication.clipboard().setText(job_copy_text(j))
            copy_btn.setText("Copied ✓")
            QTimer.singleShot(1500, lambda: copy_btn.setText("Copy job"))

        copy_btn.clicked.connect(copy_job)
        save = buttons.addButton("Save", QDialogButtonBox.AcceptRole)
        save.setObjectName("Primary")
        buttons.addButton(QDialogButtonBox.Close)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)

        def accept():
            body = {}
            if status.currentData() != j.get("status"):
                body["status"] = status.currentData()
            if notes.toPlainText() != (j.get("notes") or ""):
                body["notes"] = notes.toPlainText().strip() or None
            if body:
                jid = j["id"]
                tasks.run(lambda: self.state.api.request("PATCH", f"/api/upwork/jobs/{jid}", json_body=body),
                          lambda _r: self.reload(), lambda e: QMessageBox.warning(self, "Save", _message(e)),
                          owner=self)
            dlg.accept()

        buttons.accepted.connect(accept)
        dlg.resize(900, 680)
        dlg.exec()


# ============================================================================ waiting
class WaitingPage(QWidget):
    """A sign-up no admin has given access to yet."""

    def __init__(self, state: AppState, on_sign_out):
        super().__init__()
        self.setObjectName("Page")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(48, 48, 48, 48)
        lay.addStretch(1)
        card = Card()
        card.body.addWidget(page_header("Waiting for access"))
        card.body.addWidget(label(
            f"Your account {(state.session.user or {}).get('email', '')} is created. An admin has been told, and will "
            "give it access to Remote, Upwork, or both. Then sign out and sign in again to open it.", "Muted",
            wrap=True))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Sign out", "Primary", on_sign_out))
        card.body.addLayout(row)
        card.setMaximumWidth(560)
        lay.addWidget(card, 0, Qt.AlignHCenter)
        lay.addStretch(2)
