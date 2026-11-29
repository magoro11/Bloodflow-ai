from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.security import require_roles
from app.database import get_db
from app.models import AuditLog, BloodUnit, Facility, TemperatureEvent, User
from app.schemas import BloodGroup, Component, UnitHistoryEvent, UnitIn, UnitOut

router = APIRouter(prefix="/api/inventory", tags=["inventory"])
ACCESS_ROLES = ("network_administrator", "blood_bank_manager", "hospital_inventory_officer", "read_only_analyst")


@router.get("/units", response_model=list[UnitOut])
def list_units(
    facility_id: str | None = None,
    blood_group: BloodGroup | None = None,
    component: Component | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*ACCESS_ROLES)),
):
    query = select(BloodUnit).order_by(BloodUnit.expiry_date).limit(limit).offset(offset)
    if user.role in ("blood_bank_manager", "hospital_inventory_officer"):
        if not user.facility_id:
            raise HTTPException(status_code=403, detail="User is not assigned to a facility")
        if facility_id and facility_id != user.facility_id:
            raise HTTPException(status_code=403, detail="Cannot access another facility's inventory")
        facility_id = user.facility_id
    if facility_id:
        query = query.where(BloodUnit.facility_id == facility_id)
    if blood_group:
        query = query.where(BloodUnit.blood_group == blood_group)
    if component:
        query = query.where(BloodUnit.component == component)
    return list(db.scalars(query))


@router.post("/units", response_model=UnitOut, status_code=status.HTTP_201_CREATED)
def create_unit(
    payload: UnitIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("network_administrator", "blood_bank_manager", "hospital_inventory_officer")),
):
    if user.role in ("blood_bank_manager", "hospital_inventory_officer"):
        if not user.facility_id:
            raise HTTPException(status_code=403, detail="User is not assigned to a facility")
        if payload.facility_id != user.facility_id:
            raise HTTPException(status_code=403, detail="Cannot add inventory to another facility")
    if db.get(Facility, payload.facility_id) is None:
        raise HTTPException(status_code=404, detail="Facility not found")
    unit = BloodUnit(**payload.model_dump())
    db.add(unit)
    db.flush()
    db.add(
        AuditLog(
            user_id=user.id,
            action="unit_registered",
            entity_id=unit.id,
            details=(
                f"Unit registered at facility {unit.facility_id}; "
                f"screening={unit.screening_status}, "
                f"reservation={unit.reservation_status}, "
                f"cold_chain={unit.cold_chain_status}"
            ),
        )
    )
    db.commit()
    db.refresh(unit)
    return unit


@router.get("/units/{unit_id}/history", response_model=list[UnitHistoryEvent])
def unit_history(
    unit_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*ACCESS_ROLES)),
):
    unit = db.get(BloodUnit, unit_id)
    if unit is None:
        raise HTTPException(status_code=404, detail="Inventory unit not found")

    if user.role in ("blood_bank_manager", "hospital_inventory_officer"):
        if not user.facility_id:
            raise HTTPException(status_code=403, detail="User is not assigned to a facility")
        if unit.facility_id != user.facility_id:
            raise HTTPException(status_code=403, detail="Cannot access another facility's unit history")

    events = []

    audit_rows = db.execute(
        select(AuditLog, User)
        .outerjoin(User, AuditLog.user_id == User.id)
        .where(AuditLog.entity_id == unit.id)
        .order_by(AuditLog.created_at)
    ).all()

    for audit, actor in audit_rows:
        events.append(
            UnitHistoryEvent(
                event_type="audit",
                action=audit.action,
                timestamp=audit.created_at,
                actor_email=actor.email if actor else None,
                actor_role=actor.role if actor else None,
                details=audit.details,
            )
        )

    temperature_rows = db.execute(
        select(TemperatureEvent, User)
        .outerjoin(User, TemperatureEvent.recorded_by == User.id)
        .where(TemperatureEvent.unit_id == unit.id)
        .order_by(TemperatureEvent.recorded_at)
    ).all()

    for temperature, actor in temperature_rows:
        events.append(
            UnitHistoryEvent(
                event_type="temperature",
                action="cold_chain_event",
                timestamp=temperature.recorded_at,
                actor_email=actor.email if actor else None,
                actor_role=actor.role if actor else None,
                details=temperature.notes,
                status=temperature.status,
                temperature_c=temperature.temperature_c,
            )
        )

    events.sort(key=lambda event: event.timestamp)
    return events


@router.get("/summary")
def inventory_summary(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*ACCESS_ROLES)),
):
    query = select(func.count(BloodUnit.id)).where(
        BloodUnit.screening_status == "released",
        BloodUnit.reservation_status == "available",
        BloodUnit.cold_chain_status == "normal",
        BloodUnit.expiry_date >= date.today(),
    )
    facility_query = select(func.count(Facility.id))
    if user.role in ("blood_bank_manager", "hospital_inventory_officer"):
        if not user.facility_id:
            raise HTTPException(status_code=403, detail="User is not assigned to a facility")
        query = query.where(BloodUnit.facility_id == user.facility_id)
        facility_query = facility_query.where(Facility.id == user.facility_id)
    return {
        "eligible_units": db.scalar(query) or 0,
        "facility_count": db.scalar(facility_query) or 0,
        "synthetic_data": True,
    }
