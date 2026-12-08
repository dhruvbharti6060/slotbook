import threading
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from slotbook.app import create_app
from slotbook.config import ConfigError, Settings

API = {"X-API-Key": "client-key-0123456789"}
ADMIN = {"X-API-Key": "admin-key-0123456789ab"}
NOW = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)  # a Monday
MON = date(2026, 12, 14)  # next Monday
TODAY_MON = date(2026, 12, 7)


@pytest.fixture()
def settings(tmp_path):
    return Settings(
        db_path=str(tmp_path / "t.db"),
        api_key="client-key-0123456789",  # envguard:ignore
        admin_key="admin-key-0123456789ab",
        timezone="UTC",
        min_lead_hours=2,
        max_days_ahead=14,
    )


@pytest.fixture()
def client(settings):
    return TestClient(create_app(settings, clock=lambda: NOW))


def add_template(client, **over):
    body = {"zone": "north", "weekday": 0, "start": "10:00", "end": "12:00", "capacity": 2, **over}
    r = client.post("/v1/admin/templates", json=body, headers=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()


def book(client, template_id, day=MON, **over):
    body = {"template_id": template_id, "date": day.isoformat(), "customer_name": "Asha", **over}
    return client.post("/v1/bookings", json=body, headers=API)


def test_healthz_is_public(client):
    assert client.get("/healthz").json()["status"] == "ok"


def test_auth_required_and_scoped(client):
    assert client.get("/v1/slots?zone=north").status_code == 401
    assert client.get("/v1/slots?zone=north", headers={"X-API-Key": "nope"}).status_code == 401
    assert client.post("/v1/admin/templates", json={}, headers=API).status_code == 401
    assert client.get("/v1/slots?zone=north", headers=ADMIN).status_code == 200  # admin may use client routes


def test_config_validation(tmp_path):
    with pytest.raises(ConfigError):
        create_app(Settings(db_path=str(tmp_path / "x.db"), api_key="short", admin_key="short"))
    with pytest.raises(ConfigError):
        create_app(Settings(db_path=str(tmp_path / "x.db"), api_key="same" * 8, admin_key="same" * 8))
    with pytest.raises(ConfigError):
        create_app(Settings(db_path=str(tmp_path / "x.db"), api_key="a" * 16, admin_key="b" * 16, timezone="Mars/Base"))


def test_template_validation(client):
    bad = {"zone": "n", "weekday": 9, "start": "10:00", "end": "12:00", "capacity": 1}
    assert client.post("/v1/admin/templates", json=bad, headers=ADMIN).status_code == 422
    bad = {"zone": "n", "weekday": 1, "start": "12:00", "end": "10:00", "capacity": 1}
    assert client.post("/v1/admin/templates", json=bad, headers=ADMIN).status_code == 422
    bad = {"zone": "n", "weekday": 1, "start": "25:00", "end": "26:00", "capacity": 1}
    assert client.post("/v1/admin/templates", json=bad, headers=ADMIN).status_code == 422


def test_list_slots_respects_lead_time_and_window(client):
    add_template(client, start="09:00", end="11:00")  # today's Monday 09:00 is < 2h away -> hidden
    add_template(client, start="14:00", end="16:00")
    r = client.get("/v1/slots", params={"zone": "north", "from": "2026-12-07", "to": "2026-12-14"}, headers=API)
    assert r.status_code == 200
    got = [(s["date"], s["start"]) for s in r.json()]
    assert got == [("2026-12-07", "14:00"), ("2026-12-14", "09:00"), ("2026-12-14", "14:00")]
    # beyond max_days_ahead (14 days from 2026-12-07 -> last day 2026-12-21)
    r = client.get("/v1/slots", params={"zone": "north", "from": "2026-12-22", "to": "2027-01-30"}, headers=API)
    assert r.json() == []


def test_booking_flow_capacity_and_cancel(client):
    t = add_template(client, capacity=2)
    b1 = book(client, t["id"], order_ref="A-1")
    assert b1.status_code == 201
    assert book(client, t["id"], customer_name="Ravi").status_code == 201
    full = book(client, t["id"], customer_name="Meera")
    assert full.status_code == 409 and full.json()["code"] == "slot_full"

    slots = client.get("/v1/slots", params={"zone": "north", "from": MON.isoformat(), "to": MON.isoformat()}, headers=API).json()
    assert slots[0]["remaining"] == 0 and slots[0]["available"] is False

    cancelled = client.post(f"/v1/bookings/{b1.json()['id']}/cancel", headers=API)
    assert cancelled.json()["status"] == "cancelled"
    assert client.post(f"/v1/bookings/{b1.json()['id']}/cancel", headers=API).status_code == 200  # idempotent
    assert book(client, t["id"], customer_name="Meera").status_code == 201  # freed capacity


def test_order_ref_is_idempotent_and_guards_other_slots(client):
    t = add_template(client)
    other = add_template(client, start="14:00", end="16:00")
    first = book(client, t["id"], order_ref="ORD-9")
    again = book(client, t["id"], order_ref="ORD-9")
    assert first.status_code == 201 and again.status_code == 200
    assert first.json()["id"] == again.json()["id"]
    clash = book(client, other["id"], order_ref="ORD-9")
    assert clash.status_code == 409 and clash.json()["code"] == "order_ref_conflict"


def test_booking_rules(client):
    t = add_template(client)  # Monday
    assert book(client, t["id"], day=MON + timedelta(days=1)).json()["code"] == "wrong_weekday"
    assert book(client, t["id"], day=date(2026, 12, 28)).json()["code"] == "too_far_ahead"
    soon = add_template(client, start="09:30", end="11:00")
    assert book(client, soon["id"], day=TODAY_MON).json()["code"] == "cutoff_passed"
    assert book(client, 9999).status_code == 404
    assert client.post("/v1/bookings", json={"template_id": t["id"]}, headers=API).status_code == 422

    client.post("/v1/admin/blackouts", json={"date": MON.isoformat(), "reason": "Holiday"}, headers=ADMIN)
    assert book(client, t["id"]).json()["code"] == "blackout"
    assert client.get("/v1/slots", params={"zone": "north", "from": MON.isoformat(), "to": MON.isoformat()},
                      headers=API).json() == []


def test_zone_scoped_blackout_and_removal(client):
    t = add_template(client)
    south = add_template(client, zone="south")
    r = client.post("/v1/admin/blackouts", json={"date": MON.isoformat(), "zone": "north"}, headers=ADMIN)
    assert book(client, t["id"]).status_code == 422
    assert book(client, south["id"]).status_code == 201
    assert client.delete(f"/v1/admin/blackouts/{r.json()['id']}", headers=ADMIN).status_code == 204
    assert book(client, t["id"]).status_code == 201
    assert client.delete("/v1/admin/blackouts/999", headers=ADMIN).status_code == 404


def test_cannot_cancel_started_slot(settings):
    clock = {"now": NOW}
    c = TestClient(create_app(settings, clock=lambda: clock["now"]))
    t = add_template(c)
    b = book(c, t["id"])
    clock["now"] = datetime(2026, 12, 14, 10, 30, tzinfo=timezone.utc)
    r = c.post(f"/v1/bookings/{b.json()['id']}/cancel", headers=API)
    assert r.status_code == 422 and r.json()["code"] == "slot_started"


def test_driver_manifest_and_template_admin(client):
    t = add_template(client, capacity=5)
    late = add_template(client, start="15:00", end="17:00")
    book(client, late["id"], customer_name="Late", address="2 High St")
    book(client, t["id"], customer_name="Early", address="1 Low Rd")
    manifest = client.get("/v1/admin/bookings", params={"date": MON.isoformat()}, headers=ADMIN).json()
    assert [m["customer_name"] for m in manifest] == ["Early", "Late"]
    assert client.get("/v1/admin/bookings", params={"date": MON.isoformat(), "zone": "x"}, headers=ADMIN).json() == []

    assert client.patch(f"/v1/admin/templates/{t['id']}", json={"capacity": 9}, headers=ADMIN).json()["capacity"] == 9
    assert client.delete(f"/v1/admin/templates/{t['id']}", headers=ADMIN).status_code == 204
    assert book(client, t["id"]).status_code == 404  # deactivated
    assert client.delete("/v1/admin/templates/999", headers=ADMIN).status_code == 404


def test_timezone_cutoff_uses_local_time(tmp_path):
    s = Settings(db_path=str(tmp_path / "tz.db"), api_key="client-key-0123456789",  # envguard:ignore
                 admin_key="admin-key-0123456789ab", timezone="Asia/Kolkata", min_lead_hours=2)
    # 08:00 UTC == 13:30 IST on Monday; a 14:00 IST slot is only 30 min away -> not bookable
    c = TestClient(create_app(s, clock=lambda: NOW))
    t = add_template(c, start="14:00", end="16:00")
    assert book(c, t["id"], day=TODAY_MON).json()["code"] == "cutoff_passed"
    t2 = add_template(c, start="16:00", end="18:00")
    assert book(c, t2["id"], day=TODAY_MON).status_code == 201


def test_concurrent_bookings_never_oversell(settings):
    app = create_app(settings, clock=lambda: NOW)
    c = TestClient(app)
    t = add_template(c, capacity=3)
    results = []

    def worker(i):
        with TestClient(app) as local:
            results.append(book(local, t["id"], customer_name=f"c{i}").status_code)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    [th.start() for th in threads]
    [th.join() for th in threads]
    assert results.count(201) == 3
    assert results.count(409) == 9
