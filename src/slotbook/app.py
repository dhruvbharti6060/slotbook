"""FastAPI application factory."""

import secrets
import sqlite3
from collections.abc import Callable, Iterator
from datetime import date, datetime, timezone
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator

from . import __version__, db, service
from .config import Settings
from .service import ServiceError, parse_hhmm

Clock = Callable[[], datetime]


class TemplateIn(BaseModel):
    zone: str = Field(min_length=1, max_length=50, description="Delivery zone, e.g. a postcode area or city")
    weekday: int = Field(ge=0, le=6, description="0 = Monday ... 6 = Sunday")
    start: str = Field(description="HH:MM (24h, in the configured timezone)")
    end: str = Field(description="HH:MM (24h)")
    capacity: int = Field(ge=1, le=10000, description="Maximum deliveries in this slot")

    @field_validator("start", "end")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        parse_hhmm(v)
        return v

    @model_validator(mode="after")
    def _order(self) -> "TemplateIn":
        if parse_hhmm(self.end) <= parse_hhmm(self.start):
            raise ValueError("end must be after start")
        return self


class CapacityIn(BaseModel):
    capacity: int = Field(ge=1, le=10000)


class BlackoutIn(BaseModel):
    date: date
    zone: str | None = Field(default=None, max_length=50, description="Omit to close all zones")
    reason: str = Field(default="", max_length=200)


class BookingIn(BaseModel):
    template_id: int
    date: date
    customer_name: str = Field(min_length=1, max_length=120)
    phone: str = Field(default="", max_length=30)
    address: str = Field(default="", max_length=300)
    order_ref: str | None = Field(
        default=None, min_length=1, max_length=100,
        description="Your order id. Re-sending the same value is safe (idempotent).",
    )


def create_app(settings: Settings | None = None, clock: Clock | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.validate()
    db.init_db(settings.db_path)
    now_fn: Clock = clock or (lambda: datetime.now(timezone.utc))

    app = FastAPI(
        title="slotbook",
        version=__version__,
        description="Delivery time-slot booking with capacity limits, cut-offs and blackout dates.",
    )

    @app.exception_handler(ServiceError)
    async def _service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"code": exc.code, "message": exc.message})

    def get_conn() -> Iterator[sqlite3.Connection]:
        conn = db.connect(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    Conn = Annotated[sqlite3.Connection, Depends(get_conn)]

    def _check(key: str | None, *valid: str) -> None:
        if key and any(secrets.compare_digest(key, v) for v in valid):
            return
        raise HTTPException(status_code=401, detail="Missing or invalid X-API-Key",
                            headers={"WWW-Authenticate": "ApiKey"})

    def require_client(x_api_key: Annotated[str | None, Header()] = None) -> None:
        _check(x_api_key, settings.api_key, settings.admin_key)

    def require_admin(x_api_key: Annotated[str | None, Header()] = None) -> None:
        _check(x_api_key, settings.admin_key)

    Client = Depends(require_client)
    Admin = Depends(require_admin)

    @app.get("/healthz", tags=["ops"])
    def healthz(conn: Conn) -> dict:
        conn.execute("SELECT 1").fetchone()
        return {"status": "ok", "version": __version__}

    # ---- customer-facing -------------------------------------------------
    @app.get("/v1/slots", tags=["slots"], dependencies=[Client])
    def slots(
        conn: Conn,
        zone: Annotated[str, Query(min_length=1, max_length=50)],
        from_: Annotated[date | None, Query(alias="from")] = None,
        to: date | None = None,
    ) -> list[dict]:
        """Bookable slots for a zone, including full ones (``available: false``)."""
        found = service.list_slots(conn, settings, now_fn(), zone, from_, to)
        return [s.__dict__ for s in found]

    @app.post("/v1/bookings", tags=["bookings"], status_code=201, dependencies=[Client])
    def book(body: BookingIn, conn: Conn, response: Response) -> dict:
        booking, created = service.create_booking(
            conn, settings, now_fn(), body.template_id, body.date,
            body.customer_name, body.phone, body.address, body.order_ref,
        )
        if not created:
            response.status_code = 200
        return booking

    @app.get("/v1/bookings/{booking_id}", tags=["bookings"], dependencies=[Client])
    def get_booking(booking_id: str, conn: Conn) -> dict:
        return service.get_booking(conn, booking_id)

    @app.post("/v1/bookings/{booking_id}/cancel", tags=["bookings"], dependencies=[Client])
    def cancel(booking_id: str, conn: Conn) -> dict:
        return service.cancel_booking(conn, settings, now_fn(), booking_id)

    # ---- admin ------------------------------------------------------------
    @app.post("/v1/admin/templates", tags=["admin"], status_code=201, dependencies=[Admin])
    def add_template(body: TemplateIn, conn: Conn) -> dict:
        return service.create_template(conn, body.zone, body.weekday, body.start, body.end, body.capacity)

    @app.get("/v1/admin/templates", tags=["admin"], dependencies=[Admin])
    def templates(conn: Conn) -> list[dict]:
        return [dict(r) for r in conn.execute("SELECT * FROM templates ORDER BY zone, weekday, start")]

    @app.patch("/v1/admin/templates/{template_id}", tags=["admin"], dependencies=[Admin])
    def patch_template(template_id: int, body: CapacityIn, conn: Conn) -> dict:
        return service.update_template_capacity(conn, template_id, body.capacity)

    @app.delete("/v1/admin/templates/{template_id}", tags=["admin"], status_code=204, dependencies=[Admin])
    def remove_template(template_id: int, conn: Conn) -> Response:
        service.deactivate_template(conn, template_id)
        return Response(status_code=204)

    @app.post("/v1/admin/blackouts", tags=["admin"], status_code=201, dependencies=[Admin])
    def blackout(body: BlackoutIn, conn: Conn) -> dict:
        return service.add_blackout(conn, body.date, body.zone, body.reason)

    @app.get("/v1/admin/blackouts", tags=["admin"], dependencies=[Admin])
    def blackouts(conn: Conn) -> list[dict]:
        return service.list_blackouts(conn)

    @app.delete("/v1/admin/blackouts/{blackout_id}", tags=["admin"], status_code=204, dependencies=[Admin])
    def remove_blackout(blackout_id: int, conn: Conn) -> Response:
        service.delete_blackout(conn, blackout_id)
        return Response(status_code=204)

    @app.get("/v1/admin/bookings", tags=["admin"], dependencies=[Admin])
    def bookings_for_day(conn: Conn, date_: Annotated[date, Query(alias="date")], zone: str | None = None) -> list[dict]:
        """Driver manifest: all active bookings for a day, ordered by slot."""
        return service.list_bookings(conn, date_, zone)

    return app
