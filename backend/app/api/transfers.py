from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import accessible_facility_id, get_current_user, require_roles
from app.database import get_db
from app.models import AuditLog, TransferRequest, User
from app.schemas import TransferOut, TransferRecommendIn, TransferRejectIn
from app.services.transfers import (
    approve_transfer,
    dispatch_transfer,
    receive_transfer,
    recommend_transfer,
)

router = APIRouter(prefix="/api/transfers", tags=["transfers"])


@router.get("", response_model=list[TransferOut])
def list_transfers(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    query = select(TransferRequest).order_by(TransferRequest.created_at.desc())

    facility_id = accessible_facility_id(user)
    if facility_id:
        query = query.where(
            (TransferRequest.source_facility_id == facility_id)
            | (TransferRequest.destination_facility_id == facility_id)
        )

    return list(db.scalars(query))


@router.post("/recommend", response_model=TransferOut, status_code=status.HTTP_201_CREATED)
def create_recommendation(
    payload: TransferRecommendIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("network_administrator", "blood_bank_manager", "hospital_inventory_officer")),
):
    if user.role != "network_administrator" and not user.facility_id:
          raise HTTPException(
            status_code=403,
            detail="User is not assigned to a facility",
        )
    try:
        return recommend_transfer(
            db,
            user,
            payload.source_facility_id,
            payload.destination_facility_id,
            payload.blood_group,
            payload.component,
            payload.units,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/{transfer_id}/approve", response_model=TransferOut)
def approve(
    transfer_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("blood_bank_manager")),
):
    transfer = db.scalar(
        select(TransferRequest)
        .where(TransferRequest.id == transfer_id)
        .with_for_update()
    )
    if transfer is None:
        raise HTTPException(status_code=404, detail="Transfer not found")

    try:
        return approve_transfer(db, transfer, user)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/{transfer_id}/reject", response_model=TransferOut)
def reject(
    transfer_id: str,
    payload: TransferRejectIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("blood_bank_manager")),
):
    transfer = db.scalar(
        select(TransferRequest)
        .where(TransferRequest.id == transfer_id)
        .with_for_update()
    )
    if transfer is None:
        raise HTTPException(status_code=404, detail="Transfer not found")

    if user.facility_id != transfer.source_facility_id:
        raise HTTPException(
            status_code=403,
            detail="Only the source facility manager can reject this transfer",
        )

    if transfer.status != "recommended":
        raise HTTPException(
            status_code=409,
            detail="Only recommended transfers can be rejected",
        )

    reason = payload.reason.strip()
    if len(reason) < 5:
        raise HTTPException(
            status_code=422,
            detail="Rejection reason must contain at least 5 non-whitespace characters",
        )

    transfer.status = "rejected"
    db.add(
        AuditLog(
            user_id=user.id,
            action="transfer_rejected",
            entity_id=transfer.id,
            details=f"Rejection reason: {reason}",
        )
    )
    db.commit()
    db.refresh(transfer)
    return transfer


@router.post("/{transfer_id}/dispatch", response_model=TransferOut)
def dispatch(
    transfer_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(
        require_roles("blood_bank_manager", "hospital_inventory_officer")
    ),
):
    transfer = db.scalar(
        select(TransferRequest)
        .where(TransferRequest.id == transfer_id)
        .with_for_update()
    )
    if transfer is None:
        raise HTTPException(status_code=404, detail="Transfer not found")

    try:
        return dispatch_transfer(db, transfer, user)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/{transfer_id}/receive", response_model=TransferOut)
def receive(
    transfer_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(
        require_roles("blood_bank_manager", "hospital_inventory_officer")
    ),
):
    transfer = db.scalar(
        select(TransferRequest)
        .where(TransferRequest.id == transfer_id)
        .with_for_update()
    )
    if transfer is None:
        raise HTTPException(status_code=404, detail="Transfer not found")

    try:
        return receive_transfer(db, transfer, user)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
