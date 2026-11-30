from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import accessible_facility_id, get_current_user, require_roles
from app.database import get_db
from app.models import Facility, User
from app.schemas import FacilityChoiceOut, FacilityIn, FacilityOut

router = APIRouter(prefix="/api/facilities", tags=["facilities"])


@router.get("", response_model=list[FacilityOut])
def list_facilities(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = select(Facility).order_by(Facility.name)
    facility_id = accessible_facility_id(user)
    if facility_id:
        query = query.where(Facility.id == facility_id)
    return list(db.scalars(query))


@router.get("/public", response_model=list[FacilityChoiceOut])
def public_facility_choices(db: Session = Depends(get_db)):
    return list(db.scalars(select(Facility).order_by(Facility.name)))

@router.post("", response_model=FacilityOut, status_code=status.HTTP_201_CREATED)
def create_facility(
    payload: FacilityIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("network_administrator")),
):
    facility = Facility(**payload.model_dump(), simulated=False)
    db.add(facility)
    db.commit()
    db.refresh(facility)
    return facility
