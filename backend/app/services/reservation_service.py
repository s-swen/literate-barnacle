from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import EventSession, Reservation, ReservationAudit


class ReservationConflict(Exception):
    pass


class ReservationNotFound(Exception):
    pass


def reserve(db: Session, *, session_id: int, user_id: int) -> Reservation:
    """Create a reservation, update capacity, and write its audit row atomically."""
    try:
        # Every booking for a session takes this lock first. That serializes
        # capacity checks across concurrent requests for the same session.
        event_session = db.scalar(
            select(EventSession)
            .where(EventSession.id == session_id)
            .with_for_update()
        )
        if event_session is None:
            raise ReservationNotFound("Session not found")

        existing = db.scalar(
            select(Reservation.id).where(
                Reservation.user_id == user_id,
                Reservation.session_id == session_id,
                Reservation.status == "active",
            )
        )
        if existing is not None:
            raise ReservationConflict("An active reservation already exists")

        active_count = db.scalar(
            select(func.count())
            .select_from(Reservation)
            .where(
                Reservation.session_id == session_id,
                Reservation.status == "active",
            )
        )
        if active_count >= event_session.capacity:
            raise ReservationConflict("Session is full")

        now = datetime.now(UTC)
        reservation = Reservation(
            user_id=user_id,
            session_id=event_session.id,
            status="active",
            created_at=now,
        )
        db.add(reservation)
        db.flush()

        event_session.available_slots = event_session.capacity - active_count - 1
        db.add(
            ReservationAudit(
                reservation_id=reservation.id,
                action="created",
                actor_user_id=user_id,
                created_at=now,
            )
        )
        db.commit()
        db.refresh(reservation)
        return reservation
    except IntegrityError as exc:
        db.rollback()
        constraint_name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint_name == "uq_reservations_active_user_session":
            raise ReservationConflict("An active reservation already exists") from exc
        raise
    except Exception:
        db.rollback()
        raise


def cancel(db: Session, *, reservation_id: int, user_id: int) -> Reservation:
    """Cancel only the owner's reservation, releasing capacity exactly once."""
    try:
        reservation = db.scalar(
            select(Reservation)
            .where(Reservation.id == reservation_id)
            .with_for_update()
        )
        if reservation is None or reservation.user_id != user_id:
            raise ReservationNotFound("Reservation not found")

        # The row lock makes simultaneous retries observe the first commit.
        if reservation.status == "cancelled":
            return reservation

        event_session = db.scalar(
            select(EventSession)
            .where(EventSession.id == reservation.session_id)
            .with_for_update()
        )
        if event_session is None:
            raise ReservationNotFound("Reservation not found")

        now = datetime.now(UTC)
        reservation.status = "cancelled"
        reservation.cancelled_at = now
        db.flush()

        active_count = db.scalar(
            select(func.count())
            .select_from(Reservation)
            .where(
                Reservation.session_id == event_session.id,
                Reservation.status == "active",
            )
        )
        event_session.available_slots = event_session.capacity - active_count
        db.add(
            ReservationAudit(
                reservation_id=reservation.id,
                action="cancelled",
                actor_user_id=user_id,
                created_at=now,
            )
        )
        db.commit()
        db.refresh(reservation)
        return reservation
    except Exception:
        db.rollback()
        raise
