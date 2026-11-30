from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import accessible_facility_id, get_current_user, hash_password, require_roles
from app.database import get_db
from app.models import Facility, User
from app.schemas import ManagedUserIn, ManagedUserUpdateIn, UserOut

router = APIRouter(prefix="/api/users", tags=["users"])
USER_ADMIN_ROLES = ("network_administrator", "facility_administrator")


@router.get("", response_model=list[UserOut])
def list_users(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*USER_ADMIN_ROLES)),
):
    query = select(User).order_by(User.email)
    if user.role == "facility_administrator":
        facility_id = accessible_facility_id(user)
        query = query.where(User.facility_id == facility_id)
    return list(db.scalars(query))


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: ManagedUserIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*USER_ADMIN_ROLES)),
):
    if user.role == "facility_administrator":
        if payload.role in ("network_administrator", "facility_administrator"):
            raise HTTPException(status_code=403, detail="Only network administrators can create administrator accounts")
        accessible_facility_id(user, payload.facility_id)

    if payload.facility_id and db.get(Facility, payload.facility_id) is None:
        raise HTTPException(status_code=404, detail="Facility not found")
    if db.scalar(select(User.id).where(User.email == payload.email.lower())):
        raise HTTPException(status_code=409, detail="Email is already registered")

    new_user = User(
        email=payload.email.lower(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        facility_id=payload.facility_id,
    )
    db.add(new_user)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Email is already registered") from error
    db.refresh(new_user)
    return new_user


@router.patch("/{user_id}", response_model=UserOut)
def update_user(
    user_id: str,
    payload: ManagedUserUpdateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*USER_ADMIN_ROLES)),
):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    if user.role == "facility_administrator":
        if target.facility_id != user.facility_id:
            raise HTTPException(status_code=404, detail="User not found")
        if payload.role in ("network_administrator", "facility_administrator"):
            raise HTTPException(status_code=403, detail="Only network administrators can assign administrator roles")
        accessible_facility_id(user, payload.facility_id)

    if target.id == user.id and (target.role != payload.role or target.facility_id != payload.facility_id):
        raise HTTPException(status_code=409, detail="You cannot change your own role or facility")
    if payload.facility_id and db.get(Facility, payload.facility_id) is None:
        raise HTTPException(status_code=404, detail="Facility not found")

    target.role = payload.role
    target.facility_id = payload.facility_id
    db.commit()
    db.refresh(target)
    return target
