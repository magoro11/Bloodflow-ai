from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.security import accessible_facility_id, require_roles
from app.database import get_db
from app.models import AuditLog, BloodUnit, TemperatureEvent, TransferRequest, User
from app.schemas import TemperatureEventIn, TemperatureEventOut

router = APIRouter(prefix="/api/temperature-events", tags=["cold chain"])
WRITE_ROLES = ("network_administrator", "blood_bank_manager", "hospital_inventory_officer")


@router.get("", response_model=list[TemperatureEventOut])
def list_events(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*WRITE_ROLES, "facility_administrator", "read_only_analyst")),
):
    query = (
        select(TemperatureEvent)
        .join(BloodUnit, TemperatureEvent.unit_id == BloodUnit.id)
        .order_by(TemperatureEvent.recorded_at.desc())
        .limit(200)
    )
    facility_id = accessible_facility_id(user)
    if facility_id:
        query = query.outerjoin(
            TransferRequest,
            BloodUnit.transfer_id == TransferRequest.id,
        ).where(
            or_(
                BloodUnit.facility_id == facility_id,
                and_(
                    TransferRequest.status == "dispatched",
                    TransferRequest.destination_facility_id == facility_id,
                ),
            )
        )
    return list(db.scalars(query))


@router.post("", response_model=TemperatureEventOut, status_code=status.HTTP_201_CREATED)
def report_event(
    payload: TemperatureEventIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*WRITE_ROLES)),
):
    unit = db.get(BloodUnit, payload.unit_id)
    if unit is None:
        raise HTTPException(status_code=404, detail="Inventory unit not found")
    transfer = None
    if unit.transfer_id:
        transfer = db.scalar(
            select(TransferRequest).where(TransferRequest.id == unit.transfer_id).with_for_update()
        )
    unit = db.scalar(
        select(BloodUnit).where(BloodUnit.id == payload.unit_id).with_for_update()
    )
    if unit is None:
        raise HTTPException(status_code=404, detail="Inventory unit no longer exists")
    if (
        transfer
        and transfer.status == "dispatched"
        and user.role != "network_administrator"
    ):
        if user.facility_id not in (
            transfer.source_facility_id,
            transfer.destination_facility_id,
        ):
            raise HTTPException(
                status_code=403,
                detail="User must belong to the source or destination facility",
            )
    else:
        accessible_facility_id(user, unit.facility_id)

    unit.cold_chain_status = "breach"
    unit.screening_status = "quarantined"
    if (
        transfer
        and transfer.status in ("approved", "dispatched")
        and unit.transfer_id == transfer.id
    ):
        transfer_status_before_block = transfer.status
        transfer.status = "blocked"

        if transfer_status_before_block == "approved":
            reserved_units = db.scalars(
                select(BloodUnit)
                .where(BloodUnit.transfer_id == transfer.id)
                .order_by(BloodUnit.id)
                .with_for_update()
            )
            for reserved_unit in reserved_units:
                if reserved_unit.id != unit.id:
                    db.add(
                        AuditLog(
                            user_id=user.id,
                            action="unit_transfer_reservation_released",
                            entity_id=reserved_unit.id,
                            details=(
                                f"Reservation released because transfer {transfer.id} "
                                f"was blocked by a cold-chain breach on unit {unit.id}"
                            ),
                        )
                    )
                reserved_unit.reservation_status = "available"
                reserved_unit.transfer_id = None

            db.add(
                AuditLog(
                    user_id=user.id,
                    action="transfer_blocked",
                    entity_id=transfer.id,
                    details=(
                        "Cold-chain breach before dispatch; unaffected reservations "
                        "released and transfer requires human review"
                    ),
                )
            )

        else:
            # Dispatched stock remains reserved and linked for manual reconciliation.
            db.add(
                AuditLog(
                    user_id=user.id,
                    action="transfer_blocked_after_dispatch",
                    entity_id=transfer.id,
                    details=(
                        f"Cold-chain breach reported on unit {unit.id} after dispatch. "
                        "All transfer reservations and stock links retained for manual review."
                    ),
                )
            )
    event = TemperatureEvent(
        unit_id=unit.id,
        temperature_c=payload.temperature_c,
        notes=payload.notes,
        status="quarantined_review_required",
        recorded_by=user.id,
    )
    db.add(event)
    db.add(
        AuditLog(
            user_id=user.id,
            action="cold_chain_breach_reported",
            entity_id=unit.id,
            details="Unit quarantined pending qualified human review",
        )
    )
    db.commit()
    db.refresh(event)
    return event
