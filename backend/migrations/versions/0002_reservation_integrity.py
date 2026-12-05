"""Repair historical reservations and enforce reservation invariants.

Revision ID: 0002_reservation_integrity
Revises: 0001_initial
"""

from datetime import UTC, datetime

from alembic import op
import sqlalchemy as sa

revision = "0002_reservation_integrity"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    # Freeze application writes while the historical state is normalized and
    # the matching constraints are installed. Reads remain available.
    connection.execute(
        sa.text("LOCK TABLE sessions, reservations IN SHARE ROW EXCLUSIVE MODE")
    )
    repair_timestamp = datetime.now(UTC)

    # First keep one active reservation per user/session. The ordering makes
    # the winner deterministic, including ties on created_at.
    connection.execute(
        sa.text(
            """
            WITH ranked AS (
                SELECT
                    id,
                    row_number() OVER (
                        PARTITION BY user_id, session_id
                        ORDER BY created_at, id
                    ) AS position
                FROM reservations
                WHERE status = 'active'
            )
            UPDATE reservations AS reservation
            SET status = 'cancelled', cancelled_at = :repair_timestamp
            FROM ranked
            WHERE reservation.id = ranked.id
              AND ranked.position > 1
            """
        ),
        {"repair_timestamp": repair_timestamp},
    )

    # Then enforce each session's capacity using the same stable ordering.
    connection.execute(
        sa.text(
            """
            WITH ranked AS (
                SELECT
                    reservation.id,
                    row_number() OVER (
                        PARTITION BY reservation.session_id
                        ORDER BY reservation.created_at, reservation.id
                    ) AS position,
                    event_session.capacity
                FROM reservations AS reservation
                JOIN sessions AS event_session
                  ON event_session.id = reservation.session_id
                WHERE reservation.status = 'active'
            )
            UPDATE reservations AS reservation
            SET status = 'cancelled', cancelled_at = :repair_timestamp
            FROM ranked
            WHERE reservation.id = ranked.id
              AND ranked.position > ranked.capacity
            """
        ),
        {"repair_timestamp": repair_timestamp},
    )

    # Rebuild the denormalized counter from the final active rows.
    connection.execute(
        sa.text(
            """
            UPDATE sessions AS event_session
            SET available_slots = event_session.capacity - (
                SELECT count(*)
                FROM reservations
                WHERE reservations.session_id = event_session.id
                  AND reservations.status = 'active'
            )
            """
        )
    )

    op.create_index(
        "uq_reservations_active_user_session",
        "reservations",
        ["user_id", "session_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_check_constraint(
        "ck_sessions_available_slots_within_capacity",
        "sessions",
        "available_slots <= capacity",
    )


def downgrade() -> None:
    # The historical row repair is intentionally irreversible: deleted data is
    # not recreated and repaired reservations are not silently reactivated.
    op.drop_constraint(
        "ck_sessions_available_slots_within_capacity",
        "sessions",
        type_="check",
    )
    op.drop_index(
        "uq_reservations_active_user_session",
        table_name="reservations",
    )
