from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import event, func, select

from conftest import auth
from app.models import EventSession, Reservation, ReservationAudit


@pytest.mark.behavior("missing_session")
def test_missing_session_returns_404_without_writes(client, db):
    response = client.post("/api/sessions/999999/reservations", headers=auth())

    assert response.status_code == 404
    assert response.json() == {"detail": "Session not found"}
    assert db.scalar(select(func.count()).select_from(Reservation)) == 0
    assert db.scalar(select(func.count()).select_from(ReservationAudit)) == 0



@pytest.mark.behavior("duplicate_no_side_effects")
def test_duplicate_active_reservation_changes_nothing(client, db):
    first = client.post("/api/sessions/1/reservations", headers=auth(1))
    before_audits = db.scalar(select(func.count()).select_from(ReservationAudit))

    retry = client.post("/api/sessions/1/reservations", headers=auth(1))

    assert first.status_code == 201
    assert retry.status_code == 409
    db.expire_all()
    assert db.get(EventSession, 1).available_slots == 2
    assert db.scalar(
        select(func.count())
        .select_from(Reservation)
        .where(
            Reservation.user_id == 1,
            Reservation.session_id == 1,
            Reservation.status == "active",
        )
    ) == 1
    assert db.scalar(select(func.count()).select_from(ReservationAudit)) == before_audits

@pytest.mark.behavior("capacity")
def test_full_session_returns_409_without_creating_audit(client, db):
    for user_id in (1, 2, 3):
        response = client.post("/api/sessions/1/reservations", headers=auth(user_id))
        assert response.status_code == 201

    before_audits = db.scalar(select(func.count()).select_from(ReservationAudit))
    response = client.post("/api/sessions/1/reservations", headers=auth(4))

    assert response.status_code == 409
    db.expire_all()
    assert db.get(EventSession, 1).available_slots == 0
    assert db.scalar(select(func.count()).select_from(ReservationAudit)) == before_audits


@pytest.mark.behavior("owner_check")
def test_non_owner_cannot_cancel_reservation(client, db):
    created = client.post("/api/sessions/1/reservations", headers=auth(1))
    reservation_id = created.json()["id"]
    before_audits = db.scalar(select(func.count()).select_from(ReservationAudit))

    response = client.post(
        f"/api/reservations/{reservation_id}/cancel", headers=auth(2)
    )

    assert response.status_code == 404
    db.expire_all()
    reservation = db.get(Reservation, reservation_id)
    assert reservation.status == "active"
    assert reservation.cancelled_at is None
    assert db.scalar(select(func.count()).select_from(ReservationAudit)) == before_audits


@pytest.mark.behavior("cancel_idempotency")
def test_repeated_cancel_releases_one_slot_and_writes_one_audit(client, db):
    created = client.post("/api/sessions/1/reservations", headers=auth())
    reservation_id = created.json()["id"]
    path = f"/api/reservations/{reservation_id}/cancel"

    first = client.post(path, headers=auth())
    second = client.post(path, headers=auth())

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    db.expire_all()
    assert db.get(EventSession, 1).available_slots == 3
    assert db.scalar(
        select(func.count())
        .select_from(ReservationAudit)
        .where(
            ReservationAudit.reservation_id == reservation_id,
            ReservationAudit.action == "cancelled",
        )
    ) == 1


@pytest.mark.behavior("active_filter")
def test_active_dashboard_filter_excludes_cancelled_reservations(client):
    created = client.post("/api/sessions/1/reservations", headers=auth())
    reservation_id = created.json()["id"]
    client.post(
        f"/api/reservations/{reservation_id}/cancel", headers=auth()
    )

    active = client.get("/api/reservations/me?status=active", headers=auth())
    cancelled = client.get("/api/reservations/me?status=cancelled", headers=auth())

    assert active.status_code == cancelled.status_code == 200
    assert active.json() == []
    assert [row["id"] for row in cancelled.json()] == [reservation_id]


@pytest.mark.behavior("audit_atomicity")
def test_audit_insert_failure_rolls_back_reservation_and_capacity(client, db):
    def fail_audit_insert(mapper, connection, target):
        raise RuntimeError("simulated audit storage failure")

    event.listen(ReservationAudit, "before_insert", fail_audit_insert)
    try:
        response = client.post("/api/sessions/1/reservations", headers=auth())
    finally:
        event.remove(ReservationAudit, "before_insert", fail_audit_insert)

    assert response.status_code == 500
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Reservation)) == 0
    assert db.scalar(select(func.count()).select_from(ReservationAudit)) == 0
    assert db.get(EventSession, 1).available_slots == 3


@pytest.mark.behavior("concurrency")
def test_concurrent_bookings_never_exceed_capacity(client, db):
    def book(user_id: int):
        return client.post("/api/sessions/2/reservations", headers=auth(user_id))

    with ThreadPoolExecutor(max_workers=3) as executor:
        responses = list(executor.map(book, (1, 2, 3)))

    assert sum(response.status_code == 201 for response in responses) == 1
    assert sum(response.status_code == 409 for response in responses) == 2
    db.expire_all()
    assert db.scalar(
        select(func.count())
        .select_from(Reservation)
        .where(Reservation.session_id == 2, Reservation.status == "active")
    ) == 1
    assert db.get(EventSession, 2).available_slots == 0


@pytest.mark.behavior("database_constraints")
def test_database_enforces_active_uniqueness_and_slot_upper_bound(db):
    from sqlalchemy import inspect

    inspector = inspect(db.get_bind())
    indexes = {
        index["name"]: index
        for index in inspector.get_indexes("reservations")
    }
    checks = {
        constraint["name"]
        for constraint in inspector.get_check_constraints("sessions")
    }

    assert "uq_reservations_active_user_session" in indexes
    assert "ck_sessions_available_slots_within_capacity" in checks
