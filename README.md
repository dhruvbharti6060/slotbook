# slotbook

[![CI](https://github.com/dhruvbharti6060/slotbook/actions/workflows/ci.yml/badge.svg)](https://github.com/dhruvbharti6060/slotbook/actions/workflows/ci.yml)

A small, self-hosted API for **delivery time slots**: "Tuesday 10:00-12:00, max 8 deliveries". Customers pick a
slot at checkout, you never overbook a driver, and each morning you pull a manifest of who gets what and when.

**Who it's for:** local shops, meal and grocery services, florists, furniture and appliance sellers, pharmacies -
anyone who promises a delivery window and currently juggles it in WhatsApp or a spreadsheet. Works behind any
storefront (Shopify webhooks, WooCommerce, a custom app) because it is just HTTP + JSON.

## What it does

- Weekly slot templates per zone with a **capacity** (e.g. `north`, Monday 10:00-12:00, 8 deliveries).
- Slots disappear automatically after the **cut-off** (default: must be booked >= 2h ahead) and beyond the
  **booking horizon** (default 14 days). Times are in your timezone, handled correctly across DST.
- **Blackout dates** for holidays - for all zones or one.
- **Never oversells**: capacity is enforced inside a database write transaction (covered by a concurrency test).
- **Idempotent bookings**: send your order id as `order_ref`; a retry returns the same booking instead of a duplicate.
- Cancel frees the capacity immediately.
- **Driver manifest** per day/zone, ordered by slot.
- Two API keys: one for your storefront, one for admin. SQLite storage - one file to back up.

## Quick start (Docker)

```bash
git clone https://github.com/dhruvbharti6060/slotbook.git && cd slotbook
cp .env.example .env           # then set the two keys (see comments inside)
docker compose up -d
curl localhost:8000/healthz    # {"status":"ok","version":"0.1.0"}
```

Interactive API docs live at `http://localhost:8000/docs`.

Without Docker: `pip install .` then `slotbook` (reads the same environment variables).

## Walkthrough

```bash
ADMIN='X-API-Key: <your SLOTBOOK_ADMIN_KEY>'
CLIENT='X-API-Key: <your SLOTBOOK_API_KEY>'

# 1. Define a slot: zone "north", Mondays (0=Mon..6=Sun) 10:00-12:00, 8 deliveries
curl -X POST localhost:8000/v1/admin/templates -H "$ADMIN" -H 'Content-Type: application/json' \
  -d '{"zone":"north","weekday":0,"start":"10:00","end":"12:00","capacity":8}'

# 2. What can the customer pick?
curl -H "$CLIENT" 'localhost:8000/v1/slots?zone=north'

# 3. Book it (safe to retry thanks to order_ref)
curl -X POST localhost:8000/v1/bookings -H "$CLIENT" -H 'Content-Type: application/json' \
  -d '{"template_id":1,"date":"2026-12-14","customer_name":"Asha","phone":"+91...","address":"12 MG Road","order_ref":"ORD-1042"}'

# 4. Morning manifest for the driver
curl -H "$ADMIN" 'localhost:8000/v1/admin/bookings?date=2026-12-14&zone=north'

# 5. Close a day (holiday)
curl -X POST localhost:8000/v1/admin/blackouts -H "$ADMIN" -H 'Content-Type: application/json' \
  -d '{"date":"2026-12-25","reason":"Christmas"}'
```

### Endpoints

| Method & path | Auth | Purpose |
| --- | --- | --- |
| `GET /healthz` | none | liveness/DB check |
| `GET /v1/slots?zone=&from=&to=` | client | slots with `remaining`/`available` |
| `POST /v1/bookings` | client | create booking (201, or 200 if `order_ref` already booked) |
| `GET /v1/bookings/{id}` | client | read a booking |
| `POST /v1/bookings/{id}/cancel` | client | cancel (idempotent; not after the slot started) |
| `POST/GET /v1/admin/templates`, `PATCH/DELETE .../{id}` | admin | manage slot templates (delete = deactivate) |
| `POST/GET /v1/admin/blackouts`, `DELETE .../{id}` | admin | manage closed dates |
| `GET /v1/admin/bookings?date=&zone=` | admin | driver manifest |

The admin key is also accepted on client endpoints. Errors are `{"code": "...", "message": "..."}` with codes such as
`slot_full` (409), `cutoff_passed`, `too_far_ahead`, `blackout`, `wrong_weekday` (422).

### Configuration

| Variable | Default | |
| --- | --- | --- |
| `SLOTBOOK_API_KEY` | required | >= 16 chars; storefront key |
| `SLOTBOOK_ADMIN_KEY` | required | >= 16 chars; must differ from the API key |
| `SLOTBOOK_TZ` | `UTC` | IANA name, e.g. `Asia/Kolkata`, `Europe/London` |
| `SLOTBOOK_MIN_LEAD_HOURS` | `2` | booking cut-off before slot start |
| `SLOTBOOK_MAX_DAYS_AHEAD` | `14` | booking horizon |
| `SLOTBOOK_DB` | `slotbook.db` | SQLite path (`/data/slotbook.db` in Docker) |
| `SLOTBOOK_HOST` / `SLOTBOOK_PORT` | `0.0.0.0` / `8000` | listen address |

The server refuses to start with missing/weak keys or an unknown timezone.

## Running in production

- Put it behind a TLS-terminating reverse proxy (Caddy, nginx, a cloud load balancer). API keys are sent in a header.
- Mount a persistent volume on `/data` and back up `slotbook.db` (SQLite WAL mode; use `sqlite3 slotbook.db ".backup out.db"`).
- Run **one instance**: SQLite serialises writes, which is plenty for thousands of bookings per day, and keeps overbooking impossible.
  Need several instances or high write volume? Swap the storage layer for Postgres (all SQL is in `service.py` / `db.py`).
- Use `/healthz` for container/uptime checks.
- Keep the customer-facing key out of browser code if you can - call slotbook from your server. If you must call it from a
  browser, understand that anyone can read the key (it can only list slots, book and cancel).
- Personal data (name, phone, address) is stored in plain text in the database: protect the volume and delete old rows per your privacy policy.

## Development

```bash
pip install -e ".[dev]"
pytest
```

## License

MIT
