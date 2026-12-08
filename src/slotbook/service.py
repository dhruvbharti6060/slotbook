"""Business rules: slot listing, booking with capacity enforcement, cancellation."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from .config import Settings


class ServiceError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def parse_hhmm(value: str) -> time:
    try:
        hh, mm = value.split(":")
        return time(int(hh), int(mm))
    except Exception as exc:
        raise ValueError(f"expected HH:MM, got {value!r}") from exc


def _slot_start(d: date, start: str, settings: Settings) -> datetime:
    return datetime.combine(d, parse_hhmm(start), tzinfo=settings.tz)


def _is_blackout(conn: sqlite3.Connection, d: date, zone: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM blackouts WHERE date = ? AND (zone IS NULL OR zone = ?) LIMIT 1",
        (d.isoformat(), zone),
    ).fetchone()
    return row is not None


def _booked_count(conn: sqlite3.Connection, template_id: int, d: date) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM bookings WHERE template_id = ? AND date = ? AND status = 'booked'",
        (template_id, d.isoformat()),
    ).fetchone()[0]


@dataclass(frozen=True)
class SlotView:
    template_id: int
    zone: str
    date: str
    start: str
    end: str
    capacity: int
    remaining: int
    available: bool


def bookable_window(now: datetime, settings: Settings) -> tuple[datetime, date]:
    """Earliest bookable slot start and last bookable date."""
    earliest = now + timedelta(hours=settings.min_lead_hours)
    last_day = now.astimezone(settings.tz).date() + timedelta(days=settings.max_days_ahead)
    return earliest, last_day


def list_slots(
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    zone: str,
    from_date: date | None,
    to_date: date | None,
) -> list[SlotView]:
    earliest, last_day = bookable_window(now, settings)
    today = now.astimezone(settings.tz).date()
    start_day = max(from_date or today, today)
    end_day = min(to_date or last_day, last_day)
    slots: list[SlotView] = []
    day = start_day
    while day <= end_day:
        if not _is_blackout(conn, day, zone):
            templates = conn.execute(
                "SELECT * FROM templates WHERE zone = ? AND weekday = ? AND active = 1 ORDER BY start",
                (zone, day.weekday()),
            ).fetchall()
            for t in templates:
                if _slot_start(day, t["start"], settings) < earliest:
                    continue
                remaining = max(0, t["capacity"] - _booked_count(conn, t["id"], day))
                slots.append(
                    SlotView(t["id"], t["zone"], day.isoformat(), t["start"], t["end"],
                             t["capacity"], remaining, remaining > 0)
                )
        day += timedelta(days=1)
    return slots


def create_template(conn: sqlite3.Connection, zone: str, weekday: int, start: str, end: str, capacity: int) -> dict:
    cur = conn.execute(
        'INSERT INTO templates (zone, weekday, start, "end", capacity) VALUES (?, ?, ?, ?, ?)',
        (zone, weekday, start, end, capacity),
    )
    return dict(conn.execute("SELECT * FROM templates WHERE id = ?", (cur.lastrowid,)).fetchone())


def update_template_capacity(conn: sqlite3.Connection, template_id: int, capacity: int) -> dict:
    cur = conn.execute("UPDATE templates SET capacity = ? WHERE id = ?", (capacity, template_id))
    if cur.rowcount == 0:
        raise ServiceError(404, "template_not_found", "Template not found")
    return dict(conn.execute("SELECT * FROM templates WHERE id = ?", (template_id,)).fetchone())


def deactivate_template(conn: sqlite3.Connection, template_id: int) -> None:
    cur = conn.execute("UPDATE templates SET active = 0 WHERE id = ?", (template_id,))
    if cur.rowcount == 0:
        raise ServiceError(404, "template_not_found", "Template not found")


def _row_to_booking(row: sqlite3.Row) -> dict:
    return dict(row)


def create_booking(
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    template_id: int,
    day: date,
    customer_name: str,
    phone: str,
    address: str,
    order_ref: str | None,
) -> tuple[dict, bool]:
    """Create a booking. Returns ``(booking, created)``.

    Re-sending the same ``order_ref`` returns the existing booking (``created=False``)
    so clients can safely retry. Capacity is enforced inside a write transaction so
    concurrent requests can never oversell a slot.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        if order_ref:
            existing = conn.execute(
                "SELECT * FROM bookings WHERE order_ref = ? AND status = 'booked'", (order_ref,)
            ).fetchone()
            if existing:
                if existing["template_id"] != template_id or existing["date"] != day.isoformat():
                    raise ServiceError(409, "order_ref_conflict",
                                       "order_ref is already booked for a different slot; cancel it first")
                conn.execute("COMMIT")
                return _row_to_booking(existing), False

        t = conn.execute("SELECT * FROM templates WHERE id = ? AND active = 1", (template_id,)).fetchone()
        if t is None:
            raise ServiceError(404, "template_not_found", "Slot not found")
        if day.weekday() != t["weekday"]:
            raise ServiceError(422, "wrong_weekday", "Date does not fall on this slot's weekday")
        earliest, last_day = bookable_window(now, settings)
        if day > last_day:
            raise ServiceError(422, "too_far_ahead", f"Bookings open at most {settings.max_days_ahead} days ahead")
        if _slot_start(day, t["start"], settings) < earliest:
            raise ServiceError(422, "cutoff_passed",
                               f"Slots must be booked at least {settings.min_lead_hours:g} hours ahead")
        if _is_blackout(conn, day, t["zone"]):
            raise ServiceError(422, "blackout", "No deliveries on this date")
        if _booked_count(conn, template_id, day) >= t["capacity"]:
            raise ServiceError(409, "slot_full", "This slot is fully booked")

        booking_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO bookings (id, template_id, date, customer_name, phone, address, order_ref, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (booking_id, template_id, day.isoformat(), customer_name, phone, address, order_ref,
             now.astimezone(timezone.utc).isoformat()),
        )
        row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        conn.execute("COMMIT")
        return _row_to_booking(row), True
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def get_booking(conn: sqlite3.Connection, booking_id: str) -> dict:
    row = conn.execute(
        "SELECT b.*, t.zone, t.start, t.\"end\" FROM bookings b JOIN templates t ON t.id = b.template_id "
        "WHERE b.id = ?",
        (booking_id,),
    ).fetchone()
    if row is None:
        raise ServiceError(404, "booking_not_found", "Booking not found")
    return dict(row)


def cancel_booking(conn: sqlite3.Connection, settings: Settings, now: datetime, booking_id: str) -> dict:
    booking = get_booking(conn, booking_id)
    if booking["status"] == "cancelled":
        return booking
    if _slot_start(date.fromisoformat(booking["date"]), booking["start"], settings) <= now:
        raise ServiceError(422, "slot_started", "Cannot cancel a slot that has already started")
    conn.execute(
        "UPDATE bookings SET status = 'cancelled', cancelled_at = ? WHERE id = ? AND status = 'booked'",
        (now.astimezone(timezone.utc).isoformat(), booking_id),
    )
    return get_booking(conn, booking_id)


def list_bookings(conn: sqlite3.Connection, day: date, zone: str | None) -> list[dict]:
    sql = (
        "SELECT b.*, t.zone, t.start, t.\"end\" FROM bookings b JOIN templates t ON t.id = b.template_id "
        "WHERE b.date = ? AND b.status = 'booked'"
    )
    params: list = [day.isoformat()]
    if zone:
        sql += " AND t.zone = ?"
        params.append(zone)
    sql += " ORDER BY t.start, b.created_at"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def add_blackout(conn: sqlite3.Connection, day: date, zone: str | None, reason: str) -> dict:
    cur = conn.execute("INSERT INTO blackouts (date, zone, reason) VALUES (?, ?, ?)", (day.isoformat(), zone, reason))
    return dict(conn.execute("SELECT * FROM blackouts WHERE id = ?", (cur.lastrowid,)).fetchone())


def list_blackouts(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM blackouts ORDER BY date").fetchall()]


def delete_blackout(conn: sqlite3.Connection, blackout_id: int) -> None:
    cur = conn.execute("DELETE FROM blackouts WHERE id = ?", (blackout_id,))
    if cur.rowcount == 0:
        raise ServiceError(404, "blackout_not_found", "Blackout not found")
