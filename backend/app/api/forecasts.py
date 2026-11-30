from app.services.backtesting import backtest_moving_average
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.security import accessible_facility_id, get_current_user
from app.database import get_db
from app.models import Facility, User
from app.schemas import BloodGroup, Component, ForecastOut
from app.services.forecasting import moving_average_forecast

router = APIRouter(prefix="/api/forecasts", tags=["forecasts"])


@router.get("", response_model=ForecastOut)
def forecast(
    facility_id: str,
    blood_group: BloodGroup = "O+",
    component: Component = "red_blood_cells",
    horizon_days: int = Query(default=7, ge=1, le=30),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    accessible_facility_id(user, facility_id)
    if db.get(Facility, facility_id) is None:
        raise HTTPException(status_code=404, detail="Facility not found")
    return moving_average_forecast(db, facility_id, blood_group, component, horizon_days)

@router.get("/backtest")
def forecast_backtest(
    facility_id: str,
    blood_group: BloodGroup = "O+",
    component: Component = "red_blood_cells",
    horizon_days: int = Query(default=7, ge=1, le=30),
    evaluation_days: int = Query(default=30, ge=1, le=90),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    accessible_facility_id(user, facility_id)
    if db.get(Facility, facility_id) is None:
        raise HTTPException(
            status_code=404,
            detail="Facility not found",
        )

    return backtest_moving_average(
        db=db,
        facility_id=facility_id,
        blood_group=blood_group,
        component=component,
        horizon_days=horizon_days,
        evaluation_days=evaluation_days,
    )
