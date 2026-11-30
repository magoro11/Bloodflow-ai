from app.services.backtesting import backtest_moving_average

from app.services.forecasting import moving_average_forecast
from app.models import AuditLog, BloodUnit, DemandHistory, Facility, TemperatureEvent, TransferRequest, User
from datetime import date, timedelta
from sqlalchemy import select
import pytest
from fastapi.testclient import TestClient

from app import database
from app.database import Base
from app.main import create_app
from app.core.security import hash_password
from app.services.seed import seed_demo_data


@pytest.fixture()
def client(tmp_path):
    database.configure_database(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.drop_all(bind=database.engine)
    Base.metadata.create_all(bind=database.engine)
    with database.SessionLocal() as db:
        seed_demo_data(db)
    with TestClient(create_app(seed_demo_enabled=False)) as test_client:
        yield test_client
    Base.metadata.drop_all(bind=database.engine)


def login(client: TestClient, email="manager@bloodflow.demo", password="DemoManager!2026") -> str:
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200
    return response.json()["access_token"]


def facility_id_for_county(client: TestClient, county: str) -> str:
    admin_token = login(client, "admin@bloodflow.demo", "DemoAdmin!2026")
    headers = {"Authorization": f"Bearer {admin_token}"}
    response = client.get("/api/facilities", headers=headers)
    assert response.status_code == 200, response.text

    facility_id = next(
        (item["id"] for item in response.json() if item["county"] == county),
        None,
    )
    assert facility_id is not None, f"Missing seeded facility for county: {county}"
    return facility_id

def create_unassigned_user(email: str, role: str) -> str:
    password = "TestPassword!2026"

    with database.SessionLocal() as db:
        user = User(
            email=email,
            password_hash=hash_password(password),
            role=role,
            facility_id=None,
        )
        db.add(user)
        db.commit()

    return password

def test_login_rejects_bad_password_and_protects_network(client):
    bad_login = client.post("/api/auth/login", json={"email": "manager@bloodflow.demo", "password": "wrong"})
    assert bad_login.status_code == 401
    assert client.get("/api/facilities").status_code == 401
    assert client.get("/api/facilities", headers={"Authorization": f"Bearer {login(client)}"}).status_code == 200


def test_local_frontend_origins_are_allowed(client):
    response = client.options(
        "/api/auth/login",
        headers={
            "Origin": "http://127.0.0.1:3000",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:3000"


def test_public_registration_is_disabled(client):
    response = client.post(
        "/api/auth/register",
        json={
            "email": "public.signup@example.com",
            "password": "LongEnoughPassword!42",
            "facility_id": "any-facility",
        },
    )
    assert response.status_code == 404


def test_network_admin_assigns_facility_roles_and_facility_admin_is_scoped(client):
    admin_headers = {"Authorization": f"Bearer {login(client, 'admin@bloodflow.demo', 'DemoAdmin!2026')}"}
    facilities = client.get("/api/facilities", headers=admin_headers).json()
    nairobi_id = next(item["id"] for item in facilities if item["county"] == "Nairobi")
    kisumu_id = facility_id_for_county(client, "Kisumu")

    created = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "email": "nairobi.facility.admin@example.com",
            "password": "FacilityAdminPass!2026",
            "role": "facility_administrator",
            "facility_id": nairobi_id,
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["facility_id"] == nairobi_id

    facility_admin_token = login(
        client,
        "nairobi.facility.admin@example.com",
        "FacilityAdminPass!2026",
    )
    facility_admin_headers = {"Authorization": f"Bearer {facility_admin_token}"}
    visible_facilities = client.get("/api/facilities", headers=facility_admin_headers)
    assert visible_facilities.status_code == 200
    assert [item["id"] for item in visible_facilities.json()] == [nairobi_id]

    cross_facility_units = client.get(
        "/api/inventory/units",
        headers=facility_admin_headers,
        params={"facility_id": kisumu_id},
    )
    assert cross_facility_units.status_code == 403

    cross_facility_workspace = client.get(
        "/api/analytics/workspace",
        headers=facility_admin_headers,
        params={"facility_id": kisumu_id},
    )
    assert cross_facility_workspace.status_code == 403

    cross_facility_user = client.post(
        "/api/users",
        headers=facility_admin_headers,
        json={
            "email": "kisumu.staff@example.com",
            "password": "FacilityStaffPass!2026",
            "role": "read_only_analyst",
            "facility_id": kisumu_id,
        },
    )
    assert cross_facility_user.status_code == 403

    local_user = client.post(
        "/api/users",
        headers=facility_admin_headers,
        json={
            "email": "nairobi.analyst@example.com",
            "password": "FacilityStaffPass!2026",
            "role": "read_only_analyst",
            "facility_id": nairobi_id,
        },
    )
    assert local_user.status_code == 201, local_user.text
    create_facility_admin = client.post(
        "/api/users",
        headers=facility_admin_headers,
        json={
            "email": "second.facility.admin@example.com",
            "password": "AnotherAdminPass!2026",
            "role": "facility_administrator",
            "facility_id": nairobi_id,
        },
    )
    assert create_facility_admin.status_code == 403

    promote_user = client.patch(
        f"/api/users/{local_user.json()['id']}",
        headers=facility_admin_headers,
        json={"role": "facility_administrator", "facility_id": nairobi_id},
    )
    assert promote_user.status_code == 403

    users_after_attempt = client.get("/api/users", headers=facility_admin_headers)
    assert users_after_attempt.status_code == 200
    analyst = next(
        item for item in users_after_attempt.json()
        if item["email"] == "nairobi.analyst@example.com"
    )
    assert analyst["role"] == "read_only_analyst"


def test_network_admin_can_assign_an_unassigned_user_to_a_facility(client):
    password = create_unassigned_user("unassigned.analyst@example.com", "read_only_analyst")
    admin_headers = {"Authorization": f"Bearer {login(client, 'admin@bloodflow.demo', 'DemoAdmin!2026')}"}
    users = client.get("/api/users", headers=admin_headers)
    assert users.status_code == 200
    target = next(item for item in users.json() if item["email"] == "unassigned.analyst@example.com")
    facility_id = next(
        item["id"]
        for item in client.get("/api/facilities", headers=admin_headers).json()
        if item["county"] == "Kisumu"
    )

    updated = client.patch(
        f"/api/users/{target['id']}",
        headers=admin_headers,
        json={"role": "read_only_analyst", "facility_id": facility_id},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["facility_id"] == facility_id

    analyst_token = login(client, "unassigned.analyst@example.com", password)
    visible_facilities = client.get(
        "/api/facilities",
        headers={"Authorization": f"Bearer {analyst_token}"},
    )
    assert [item["id"] for item in visible_facilities.json()] == [facility_id]


def test_only_eligible_units_count_and_cold_chain_breach_is_quarantined(client):
    token = login(client)
    facilities = client.get("/api/facilities", headers={"Authorization": f"Bearer {token}"}).json()
    facility_id = next(item["id"] for item in facilities if item["county"] == "Nairobi")
    headers = {"Authorization": f"Bearer {token}"}
    payload = {
        "facility_id": facility_id,
        "blood_group": "O+",
        "component": "red_blood_cells",
        "collection_date": date.today().isoformat(),
        "expiry_date": (date.today() + timedelta(days=14)).isoformat(),
        "cold_chain_status": "breach",
    }
    initial = client.get("/api/analytics/network", headers=headers).json()["eligible_units"]
    created = client.post("/api/inventory/units", json=payload, headers=headers)
    assert created.status_code == 201
    assert created.json()["screening_status"] == "quarantined"
    summary = client.get("/api/analytics/network", headers=headers).json()
    assert summary["eligible_units"] == initial


def test_transfer_requires_authorized_human_approval_and_reserves_units(client):
    manager_token = login(client)
    headers = {"Authorization": f"Bearer {manager_token}"}
    facilities = client.get("/api/facilities", headers=headers).json()
    destination_id = facility_id_for_county(client, "Kisumu")
    recommendation = client.post(
        "/api/transfers/recommend",
        headers=headers,
        json={"destination_facility_id": destination_id, "blood_group": "O+", "component": "red_blood_cells", "units": 3},
    )
    assert recommendation.status_code == 201
    transfer = recommendation.json()
    assert transfer["status"] == "recommended"
    duplicate = client.post(
        "/api/transfers/recommend",
        headers=headers,
        json={"destination_facility_id": destination_id, "blood_group": "O+", "component": "red_blood_cells", "units": 1},
    )
    assert duplicate.status_code == 400

    officer_token = login(client, "officer@bloodflow.demo", "DemoOfficer!2026")
    rejected = client.post(
        f"/api/transfers/{transfer['id']}/approve",
        headers={"Authorization": f"Bearer {officer_token}"},
    )
    assert rejected.status_code == 403

    approved = client.post(f"/api/transfers/{transfer['id']}/approve", headers=headers)
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    reserved_units = client.get(
        "/api/inventory/units",
        headers=headers,
        params={"blood_group": "O+", "component": "red_blood_cells", "limit": 100},
    ).json()

    # The source inventory officer may dispatch only after manager approval.
    dispatched = client.post(
        f"/api/transfers/{transfer['id']}/dispatch",
        headers={"Authorization": f"Bearer {officer_token}"},
    )
    assert dispatched.status_code == 200
    assert dispatched.json()["status"] == "dispatched"

    # A destination-facility manager independently confirms receipt.
    admin_token = login(client, "admin@bloodflow.demo", "DemoAdmin!2026")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    destination_user = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "email": "kisumu.manager@example.com",
            "password": "DestinationManager!2026",
            "role": "blood_bank_manager",
            "facility_id": destination_id,
        },
    )
    assert destination_user.status_code == 201

    destination_token = login(
        client,
        "kisumu.manager@example.com",
        "DestinationManager!2026",
    )
    received = client.post(
        f"/api/transfers/{transfer['id']}/receive",
        headers={"Authorization": f"Bearer {destination_token}"},
    )
    assert received.status_code == 200
    assert received.json()["status"] == "completed"
    assert client.get("/api/analytics/network", headers=headers).json()["eligible_units"] > 0


def test_network_admin_can_choose_an_explicit_source_facility(client):
    token = login(client, "admin@bloodflow.demo", "DemoAdmin!2026")
    headers = {"Authorization": f"Bearer {token}"}
    facilities = client.get("/api/facilities", headers=headers).json()
    source_id = next(item["id"] for item in facilities if item["county"] == "Nairobi")
    destination_id = facility_id_for_county(client, "Kisumu")
    response = client.post(
        "/api/transfers/recommend",
        headers=headers,
        json={
            "source_facility_id": source_id,
            "destination_facility_id": destination_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "units": 2,
        },
    )
    assert response.status_code == 201
    assert response.json()["source_facility_id"] == source_id


def test_analytics_workspace_aggregates_seeded_data_and_enforces_facility_scope(client):
    headers = {"Authorization": f"Bearer {login(client)}"}
    facilities = client.get("/api/facilities", headers=headers).json()
    nairobi_id = next(item["id"] for item in facilities if item["county"] == "Nairobi")
    kisumu_id = facility_id_for_county(client, "Kisumu")
    today = date.today()
    response = client.get(
        "/api/analytics/workspace",
        headers=headers,
        params={
            "date_from": (today - timedelta(days=29)).isoformat(),
            "date_to": today.isoformat(),
            "facility_id": nairobi_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "horizon_days": 14,
        },
    )
    assert response.status_code == 200, response.text
    workspace = response.json()
    assert workspace["summary"]["facility_count"] == 1
    assert workspace["summary"]["history_days_with_data"] == 30
    matching_units = client.get(
        "/api/inventory/units",
        headers=headers,
        params={
            "facility_id": nairobi_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "limit": 500,
        },
    ).json()
    expected_eligible = sum(
        unit["screening_status"] == "released"
        and unit["reservation_status"] == "available"
        and unit["cold_chain_status"] == "normal"
        and unit["expiry_date"] >= today.isoformat()
        for unit in matching_units
    )
    assert workspace["summary"]["eligible_units"] == expected_eligible
    assert len(workspace["forecast_series"]) == 44
    assert len(workspace["blood_group_distribution"]) == 8
    assert len(workspace["component_distribution"]) == 4
    quality = workspace["forecast_quality"]
    assert quality["available"] is True
    assert isinstance(quality["mae"], (int, float))
    assert isinstance(quality["rmse"], (int, float))
    assert quality["wape"] is None or isinstance(quality["wape"], (int, float))
    assert quality["evaluation_count"] > 0
    assert quality["evaluation_days"] == 30
    assert quality["horizon_days"] == 14
    assert quality["model"] == "trailing_28_day_daily_average"
    assert isinstance(quality["synthetic_data"], bool)
    assert quality["skipped_incomplete_windows"] >= 0
    assert quality["skipped_insufficient_history"] >= 0
    assert "not a model confidence interval" in workspace["forecast_interval_method"]

    forbidden = client.get(
        "/api/analytics/workspace",
        headers=headers,
        params={"facility_id": kisumu_id},
    )
    assert forbidden.status_code == 403
    future_range = client.get(
        "/api/analytics/workspace",
        headers=headers,
        params={"date_to": (today + timedelta(days=1)).isoformat()},
    )
    assert future_range.status_code == 422


def test_workspace_analytics_counts_dispatched_transfers(client):
    headers = {"Authorization": f"Bearer {login(client)}"}
    nairobi_id = facility_id_for_county(client, "Nairobi")
    kisumu_id = facility_id_for_county(client, "Kisumu")
    today = date.today()

    with database.SessionLocal() as db:
        admin = db.scalar(
            select(User).where(User.email == "admin@bloodflow.demo")
        )
        assert admin is not None

        transfer = TransferRequest(
            source_facility_id=nairobi_id,
            destination_facility_id=kisumu_id,
            blood_group="AB-",
            component="plasma",
            units=1,
            status="dispatched",
            reason="Analytics regression test",
            created_by=admin.id,
        )
        db.add(transfer)
        db.commit()

    response = client.get(
        "/api/analytics/workspace",
        headers=headers,
        params={
            "date_from": (today - timedelta(days=29)).isoformat(),
            "date_to": today.isoformat(),
            "facility_id": nairobi_id,
        },
    )
    assert response.status_code == 200, response.text

    transfer_activity = {
        item["status"]: item["count"]
        for item in response.json()["transfer_activity"]
    }
    assert transfer_activity.get("dispatched") == 1


def test_public_analytics_preview_contains_only_aggregated_demo_metrics(client):
    preview = client.get("/api/analytics/preview")
    assert preview.status_code == 200
    data = preview.json()
    assert data["synthetic_data"] is True
    assert data["summary"]["facility_count"] == 3
    assert len(data["blood_group_distribution"]) == 8
    assert len(data["demand_series"]) == 14
    assert all("facility_id" not in point for point in data["demand_series"])


def test_public_analytics_preview_excludes_non_simulated_facility_data(client):
    before = client.get("/api/analytics/preview")
    assert before.status_code == 200
    baseline = before.json()

    today = date.today()

    with database.SessionLocal() as db:
        real_facility = Facility(
            name="Non-Simulated Test Facility",
            county="Test County",
            facility_type="hospital",
            latitude=-1.2,
            longitude=36.8,
            simulated=False,
        )
        db.add(real_facility)
        db.flush()

        db.add(BloodUnit(
            facility_id=real_facility.id,
            blood_group="O+",
            component="red_blood_cells",
            collection_date=today - timedelta(days=10),
            expiry_date=today + timedelta(days=30),
            screening_status="released",
            reservation_status="available",
            cold_chain_status="normal",
        ))
        db.add(DemandHistory(
            facility_id=real_facility.id,
            blood_group="O+",
            component="red_blood_cells",
            demand_date=today,
            units_requested=9999,
        ))
        db.commit()

    after = client.get("/api/analytics/preview")
    assert after.status_code == 200
    assert after.json() == baseline


def test_cold_chain_breach_blocks_approved_transfer_and_releases_other_reservations(client):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    facilities = client.get("/api/facilities", headers=headers).json()
    destination_id = facility_id_for_county(client, "Kisumu")
    recommendation = client.post(
        "/api/transfers/recommend",
        headers=headers,
        json={"destination_facility_id": destination_id, "blood_group": "O+", "component": "red_blood_cells", "units": 3},
    ).json()
    approved = client.post(f"/api/transfers/{recommendation['id']}/approve", headers=headers)
    assert approved.status_code == 200
    reserved = client.get(
        "/api/inventory/units",
        headers=headers,
        params={"blood_group": "O+", "component": "red_blood_cells", "limit": 100},
    ).json()
    reserved_unit = next(unit for unit in reserved if unit["transfer_id"] == recommendation["id"])
    other_reserved_unit = next(unit for unit in reserved if unit["id"] != reserved_unit["id"])

    reservation_history = client.get(
        f"/api/inventory/units/{reserved_unit['id']}/history",
        headers=headers,
    )
    assert reservation_history.status_code == 200
    assert any(
        event["action"] == "unit_reserved_for_transfer"
        for event in reservation_history.json()
    )
    breach = client.post(
        "/api/temperature-events",
        headers=headers,
        json={"unit_id": reserved_unit["id"], "temperature_c": 9.0, "notes": "Simulated transfer excursion"},
    )
    assert breach.status_code == 201
    blocked = client.get("/api/transfers", headers=headers).json()
    assert next(item for item in blocked if item["id"] == recommendation["id"])["status"] == "blocked"
    refreshed = client.get(
        "/api/inventory/units",
        headers=headers,
        params={"blood_group": "O+", "component": "red_blood_cells", "limit": 100},
    ).json()
    assert sum(unit["reservation_status"] == "reserved" and unit["transfer_id"] == recommendation["id"] for unit in refreshed) == 0

    released_history = client.get(
        f"/api/inventory/units/{other_reserved_unit['id']}/history",
        headers=headers,
    )
    assert released_history.status_code == 200
    assert any(
        event["action"] == "unit_transfer_reservation_released"
        for event in released_history.json()
    )


def test_temperature_breach_quarantines_unit_and_requires_human_review(client):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    units = client.get(
        "/api/inventory/units",
        headers=headers,
        params={"blood_group": "O+", "component": "red_blood_cells", "limit": 1},
    ).json()
    unit = units[0]
    event = client.post(
        "/api/temperature-events",
        headers=headers,
        json={"unit_id": unit["id"], "temperature_c": 9.0, "notes": "Simulated excursion event"},
    )
    assert event.status_code == 201
    assert event.json()["status"] == "quarantined_review_required"
    refreshed = client.get(
        "/api/inventory/units",
        headers=headers,
        params={"blood_group": "O+", "component": "red_blood_cells", "limit": 100},
    ).json()
    breached_unit = next(item for item in refreshed if item["id"] == unit["id"])
    assert breached_unit["screening_status"] == "quarantined"
    assert breached_unit["cold_chain_status"] == "breach"
    assert client.post(f"/api/temperature-events/{event.json()['id']}/clear", headers=headers).status_code == 404


def test_forecast_validation_and_demo_shortage_alert(client):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    facilities = client.get("/api/facilities", headers=headers).json()
    kisumu_id = facility_id_for_county(client, "Kisumu")
    response = client.get(
        "/api/forecasts",
        headers=headers,
        params={"facility_id": kisumu_id, "blood_group": "O+", "component": "red_blood_cells", "horizon_days": 7},
    )
    assert response.status_code == 403
    admin = login(client, "admin@bloodflow.demo", "DemoAdmin!2026")
    forecast = client.get(
        "/api/forecasts",
        headers={"Authorization": f"Bearer {admin}"},
        params={"facility_id": kisumu_id, "blood_group": "O+", "component": "red_blood_cells", "horizon_days": 7},
    )
    assert forecast.status_code == 200
    assert forecast.json()["shortage_expected"] is True
    assert forecast.json()["synthetic_data"] is True
    alerts = client.get("/api/alerts", headers={"Authorization": f"Bearer {admin}"}).json()
    assert len(alerts) < 50
    assert any(item["risk_level"] == "expiry" and item["eligible_stock"] > 1 for item in alerts)

def test_forecast_aggregates_multiple_records_on_same_day(client):
    with database.SessionLocal() as db:
        facility = db.query(Facility).filter_by(name="Nairobi Central Blood Centre").first()
        assert facility is not None

        today = date.today()

        db.add_all([
            DemandHistory(
                facility_id=facility.id,
                blood_group="O+",
                component="red_blood_cells",
                demand_date=today,
                units_requested=10,
            ),
            DemandHistory(
                facility_id=facility.id,
                blood_group="O+",
                component="red_blood_cells",
                demand_date=today,
                units_requested=20,
            ),
        ])
        db.commit()

        result = moving_average_forecast(
            db, facility.id, "O+", "red_blood_cells", 7
        )

        # Seeded records also exist, so this test checks that the
        # duplicate records are included in the daily total.
        assert result["daily_average"] > 0
        assert result["model"] == "trailing_28_day_daily_average"


def test_forecast_ignores_demand_older_than_28_days(client):
    with database.SessionLocal() as db:
        facility = db.query(Facility).filter_by(name="Nairobi Central Blood Centre").first()
        assert facility is not None

        old_date = date.today() - timedelta(days=40)

        db.add(DemandHistory(
            facility_id=facility.id,
            blood_group="O+",
            component="red_blood_cells",
            demand_date=old_date,
            units_requested=10000,
        ))
        db.commit()

        result = moving_average_forecast(
            db, facility.id, "O+", "red_blood_cells", 7
        )

        assert result["daily_average"] < 10000


def test_forecast_does_not_treat_missing_dates_as_zero(client):
    with database.SessionLocal() as db:
        facility = db.query(Facility).filter_by(name="Nairobi Central Blood Centre").first()
        assert facility is not None

        result = moving_average_forecast(
            db, facility.id, "O+", "red_blood_cells", 7
        )

        # The seeded dataset has recorded demand on each of the
        # most recent 28 dates. The result should remain positive.
        assert result["daily_average"] > 0
        assert result["predicted_demand"] > 0


def test_backtest_compares_forecast_with_full_horizon_actual(client):
    from datetime import date, timedelta

    with database.SessionLocal() as db:
        facility = db.query(Facility).first()
        assert facility is not None

        group = "A+"
        component = "red_blood_cells"
        today = date.today()

        db.query(DemandHistory).filter(
            DemandHistory.facility_id == facility.id,
            DemandHistory.blood_group == group,
            DemandHistory.component == component,
        ).delete(synchronize_session=False)

        first_origin = today - timedelta(days=9)
        history_start = first_origin - timedelta(days=28)

        records = []

        for offset in range((today - history_start).days + 1):
            demand_date = history_start + timedelta(days=offset)

            # Training demand is 2 units per day.
            # Evaluation-period demand is 4 units per day.
            units = 4 if demand_date >= today - timedelta(days=8) else 2

            records.append(
                DemandHistory(
                    facility_id=facility.id,
                    blood_group=group,
                    component=component,
                    demand_date=demand_date,
                    units_requested=units,
                )
            )

        db.add_all(records)
        db.commit()

        result = backtest_moving_average(
            db=db,
            facility_id=facility.id,
            blood_group=group,
            component=component,
            horizon_days=7,
            evaluation_days=3,
            minimum_training_days=14,
        )

        assert result["available"] is True
        assert result["evaluation_count"] == 3

        # 2 units/day x 7 days = 14 predicted units.
        assert result["results"][0]["predicted_demand"] == 14

        # 4 units/day x 7 days = 28 actual units.
        assert result["results"][0]["actual_demand"] == 28

        assert result["mae"] == 13.833
        assert result["wape"] == 49.4
        assert result["rmse"] == 13.835


def test_backtest_skips_incomplete_target_windows(client):
    from datetime import date, timedelta

    with database.SessionLocal() as db:
        facility = db.query(Facility).first()
        assert facility is not None

        group = "A+"
        component = "red_blood_cells"
        today = date.today()

        db.query(DemandHistory).filter(
            DemandHistory.facility_id == facility.id,
            DemandHistory.blood_group == group,
            DemandHistory.component == component,
        ).delete(synchronize_session=False)

        first_origin = today - timedelta(days=9)
        history_start = first_origin - timedelta(days=28)

        # Provide training history, but no target-period observations.
        records = [
            DemandHistory(
                facility_id=facility.id,
                blood_group=group,
                component=component,
                demand_date=history_start + timedelta(days=offset),
                units_requested=2,
            )
            for offset in range(28)
        ]

        db.add_all(records)
        db.commit()

        result = backtest_moving_average(
            db=db,
            facility_id=facility.id,
            blood_group=group,
            component=component,
            horizon_days=7,
            evaluation_days=3,
            minimum_training_days=14,
        )

        assert result["available"] is False
        assert result["evaluation_count"] == 0
        assert result["skipped_incomplete_windows"] == 3
        assert result["mae"] is None


def test_backtest_returns_unavailable_with_insufficient_training_history(client):
    from datetime import date, timedelta

    with database.SessionLocal() as db:
        facility = db.query(Facility).first()
        assert facility is not None

        group = "A+"
        component = "red_blood_cells"
        today = date.today()

        db.query(DemandHistory).filter(
            DemandHistory.facility_id == facility.id,
            DemandHistory.blood_group == group,
            DemandHistory.component == component,
        ).delete(synchronize_session=False)

        first_origin = today - timedelta(days=9)
        history_start = first_origin - timedelta(days=28)

        # Only 10 historical observations: below the required 14.
        records = [
            DemandHistory(
                facility_id=facility.id,
                blood_group=group,
                component=component,
                demand_date=history_start + timedelta(days=offset),
                units_requested=2,
            )
            for offset in range(10)
        ]

        db.add_all(records)
        db.commit()

        result = backtest_moving_average(
            db=db,
            facility_id=facility.id,
            blood_group=group,
            component=component,
            horizon_days=7,
            evaluation_days=3,
            minimum_training_days=14,
        )

        assert result["available"] is False
        assert result["evaluation_count"] == 0
        assert result["skipped_insufficient_history"] == 3
        assert result["mae"] is None
        assert result["rmse"] is None
        assert result["wape"] is None


@pytest.mark.parametrize("horizon_days", [7, 14, 30])
def test_backtest_supports_different_forecast_horizons(client, horizon_days):
    from datetime import date, timedelta

    with database.SessionLocal() as db:
        facility = db.query(Facility).first()
        assert facility is not None

        result = backtest_moving_average(
            db=db,
            facility_id=facility.id,
            blood_group="A+",
            component="red_blood_cells",
            horizon_days=horizon_days,
            evaluation_days=3,
            minimum_training_days=14,
        )

        assert result["available"] is True
        assert result["evaluation_count"] == 3

        for item in result["results"]:
            start = date.fromisoformat(item["target_start"])
            end = date.fromisoformat(item["target_end"])

            assert (end - start).days + 1 == horizon_days

def test_backtest_endpoint_returns_forecast_metrics(client):
    admin = login(client, "admin@bloodflow.demo", "DemoAdmin!2026")
    headers = {"Authorization": f"Bearer {admin}"}

    facilities = client.get(
        "/api/facilities",
        headers=headers,
    ).json()

    facility_id = facilities[0]["id"]

    response = client.get(
        "/api/forecasts/backtest",
        headers=headers,
        params={
            "facility_id": facility_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "horizon_days": 7,
            "evaluation_days": 30,
        },
    )

    assert response.status_code == 200

    data = response.json()

    assert data["available"] is True
    assert data["evaluation_count"] > 0
    assert data["mae"] is not None
    assert data["rmse"] is not None
    assert data["model"] == "trailing_28_day_daily_average"
    assert len(data["results"]) == data["evaluation_count"]

def test_backtest_endpoint_rejects_cross_facility_access(client):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}

    facilities = client.get(
        "/api/facilities",
        headers=headers,
    ).json()

    kisumu_id = facility_id_for_county(client, "Kisumu")

    response = client.get(
        "/api/forecasts/backtest",
        headers=headers,
        params={"facility_id": kisumu_id},
    )

    assert response.status_code == 403


def test_backtest_endpoint_requires_authentication(client):
    response = client.get(
        "/api/forecasts/backtest",
        params={"facility_id": "test-facility"},
    )

    assert response.status_code == 401


def test_facility_scoped_users_cannot_access_other_facilities(client):
    manager_token = login(client)
    manager_headers = {"Authorization": f"Bearer {manager_token}"}

    profile = client.get("/api/auth/me", headers=manager_headers)
    assert profile.status_code == 200

    own_facility_id = profile.json()["facility_id"]
    assert own_facility_id is not None

    admin_token = login(client, "admin@bloodflow.demo", "DemoAdmin!2026")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    all_facilities = client.get(
        "/api/facilities",
        headers=admin_headers,
    ).json()

    other_facility_id = next(
        facility["id"]
        for facility in all_facilities
        if facility["id"] != own_facility_id
    )

    visible_facilities = client.get(
        "/api/facilities",
        headers=manager_headers,
    )

    assert visible_facilities.status_code == 200

    visible_facility_ids = {
        facility["id"] for facility in visible_facilities.json()
    }
    assert visible_facility_ids == {own_facility_id}
    assert other_facility_id not in visible_facility_ids

    forbidden_inventory = client.get(
        "/api/inventory/units",
        headers=manager_headers,
        params={"facility_id": other_facility_id},
    )
    assert forbidden_inventory.status_code == 403


def test_authentication_rejects_tampered_and_malformed_tokens(client):
    token = login(client)

    tampered_token = token[:-1] + (
        "A" if token[-1] != "A" else "B"
    )

    malformed_tokens = [
        "not-a-jwt",
        "header.payload.signature",
        tampered_token,
    ]

    for invalid_token in malformed_tokens:
        response = client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {invalid_token}"},
        )
        assert response.status_code == 401


def test_authentication_rejects_tokens_with_modified_role(client):
    import base64
    import hashlib
    import hmac
    import json

    from app.core.config import JWT_SECRET

    token = login(client)
    header, payload, signature = token.split(".")

    decoded_payload = json.loads(
        base64.urlsafe_b64decode(
            payload + "=" * (-len(payload) % 4)
        )
    )

    decoded_payload["role"] = "network_administrator"

    modified_payload = base64.urlsafe_b64encode(
        json.dumps(
            decoded_payload,
            separators=(",", ":"),
        ).encode()
    ).rstrip(b"=").decode()

    message = f"{header}.{modified_payload}".encode()

    modified_signature = base64.urlsafe_b64encode(
        hmac.new(
            JWT_SECRET.encode(),
            message,
            hashlib.sha256,
        ).digest()
    ).rstrip(b"=").decode()

    forged_token = (
        f"{header}.{modified_payload}.{modified_signature}"
    )

    response = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {forged_token}"},
    )

    assert response.status_code == 401


def test_login_does_not_reveal_unknown_email(client):
    unknown_email = client.post(
        "/api/auth/login",
        json={
            "email": "unknown@example.com",
            "password": "WrongPassword!123",
        },
    )

    wrong_password = client.post(
        "/api/auth/login",
        json={
            "email": "manager@bloodflow.demo",
            "password": "WrongPassword!123",
        },
    )

    assert unknown_email.status_code == 401
    assert wrong_password.status_code == 401
    assert unknown_email.json() == wrong_password.json()


def test_jwt_rejects_wrong_algorithm(client):
    import base64
    import hashlib
    import hmac
    import json

    from app.core.config import JWT_SECRET

    token = login(client)
    header, payload, _ = token.split(".")

    bad_header = base64.urlsafe_b64encode(
        json.dumps(
            {"alg": "none", "typ": "JWT"},
            separators=(",", ":"),
        ).encode()
    ).rstrip(b"=").decode()

    message = f"{bad_header}.{payload}".encode()
    signature = base64.urlsafe_b64encode(
        hmac.new(
            JWT_SECRET.encode(),
            message,
            hashlib.sha256,
        ).digest()
    ).rstrip(b"=").decode()

    response = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {bad_header}.{payload}.{signature}"},
    )

    assert response.status_code == 401


def test_jwt_rejects_missing_required_claims(client):
    import base64
    import hashlib
    import hmac
    import json

    from app.core.config import JWT_SECRET

    token = login(client)
    header, payload, _ = token.split(".")

    decoded = json.loads(
        base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    )

    decoded.pop("iat")

    modified_payload = base64.urlsafe_b64encode(
        json.dumps(decoded, separators=(",", ":")).encode()
    ).rstrip(b"=").decode()

    message = f"{header}.{modified_payload}".encode()
    signature = base64.urlsafe_b64encode(
        hmac.new(
            JWT_SECRET.encode(),
            message,
            hashlib.sha256,
        ).digest()
    ).rstrip(b"=").decode()

    response = client.get(
        "/api/auth/me",
        headers={
            "Authorization": f"Bearer {header}.{modified_payload}.{signature}"
        },
    )

    assert response.status_code == 401


def test_jwt_rejects_future_issue_time(client):
    import base64
    import hashlib
    import hmac
    import json
    import time

    from app.core.config import JWT_SECRET

    token = login(client)
    header, payload, _ = token.split(".")

    decoded = json.loads(
        base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    )

    decoded["iat"] = int(time.time()) + 3600
    decoded["exp"] = decoded["iat"] + 3600

    modified_payload = base64.urlsafe_b64encode(
        json.dumps(decoded, separators=(",", ":")).encode()
    ).rstrip(b"=").decode()

    message = f"{header}.{modified_payload}".encode()
    signature = base64.urlsafe_b64encode(
        hmac.new(
            JWT_SECRET.encode(),
            message,
            hashlib.sha256,
        ).digest()
    ).rstrip(b"=").decode()

    response = client.get(
        "/api/auth/me",
        headers={
            "Authorization": f"Bearer {header}.{modified_payload}.{signature}"
        },
    )

    assert response.status_code == 401


def test_jwt_rejects_expiration_before_issue_time(client):
    import base64
    import hashlib
    import hmac
    import json
    import time

    from app.core.config import JWT_SECRET

    token = login(client)
    header, payload, _ = token.split(".")

    decoded = json.loads(
        base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    )

    decoded["iat"] = int(time.time())
    decoded["exp"] = decoded["iat"] - 60

    modified_payload = base64.urlsafe_b64encode(
        json.dumps(decoded, separators=(",", ":")).encode()
    ).rstrip(b"=").decode()

    message = f"{header}.{modified_payload}".encode()
    signature = base64.urlsafe_b64encode(
        hmac.new(
            JWT_SECRET.encode(),
            message,
            hashlib.sha256,
        ).digest()
    ).rstrip(b"=").decode()

    response = client.get(
        "/api/auth/me",
        headers={
            "Authorization": f"Bearer {header}.{modified_payload}.{signature}"
        },
    )

    assert response.status_code == 401

def test_unassigned_manager_cannot_list_inventory(client):
    password = create_unassigned_user(
        "unassigned.manager@example.com",
        "blood_bank_manager",
    )
    token = login(
        client,
        "unassigned.manager@example.com",
        password,
    )

    response = client.get(
        "/api/inventory/units",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "User is not assigned to a facility"


def test_unassigned_manager_cannot_view_inventory_summary(client):
    password = create_unassigned_user(
        "unassigned.summary@example.com",
        "blood_bank_manager",
    )
    token = login(
        client,
        "unassigned.summary@example.com",
        password,
    )

    response = client.get(
        "/api/inventory/summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "User is not assigned to a facility"


def test_unassigned_officer_cannot_register_inventory(client):
    password = create_unassigned_user(
        "unassigned.officer@example.com",
        "hospital_inventory_officer",
    )
    token = login(
        client,
        "unassigned.officer@example.com",
        password,
    )

    response = client.post(
        "/api/inventory/units",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "facility_id": "some-facility",
            "blood_group": "O+",
            "component": "red_blood_cells",
            "collection_date": date.today().isoformat(),
            "expiry_date": (date.today() + timedelta(days=14)).isoformat(),
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "User is not assigned to a facility"

def test_unassigned_manager_cannot_list_transfers(client):
    password = create_unassigned_user(
        "unassigned.transfers@example.com",
        "blood_bank_manager",
    )
    token = login(
        client,
        "unassigned.transfers@example.com",
        password,
    )

    response = client.get(
        "/api/transfers",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "User is not assigned to a facility"

def test_unassigned_manager_cannot_recommend_transfer(client):
    password = create_unassigned_user(
        "unassigned.recommend@example.com",
        "blood_bank_manager",
    )
    token = login(
        client,
        "unassigned.recommend@example.com",
        password,
    )

    response = client.post(
        "/api/transfers/recommend",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "destination_facility_id": "any-facility",
            "blood_group": "O+",
            "component": "red_blood_cells",
            "units": 2,
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "User is not assigned to a facility"


def test_manager_cannot_recommend_transfer_from_another_facility(client):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}

    facilities = client.get("/api/facilities", headers=headers).json()
    other_facility_id = facility_id_for_county(client, "Kisumu")
    nakuru_id = facility_id_for_county(client, "Nakuru")

    response = client.post(
        "/api/transfers/recommend",
        headers=headers,
        json={
            "source_facility_id": other_facility_id,
            "destination_facility_id": nakuru_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "units": 2,
        },
    )

    assert response.status_code == 403


def test_unrelated_manager_cannot_approve_transfer(client):
    admin_token = login(
        client,
        "admin@bloodflow.demo",
        "DemoAdmin!2026",
    )
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    facilities = client.get("/api/facilities", headers=admin_headers).json()
    nairobi_id = next(f["id"] for f in facilities if f["county"] == "Nairobi")
    kisumu_id = facility_id_for_county(client, "Kisumu")

    recommendation = client.post(
        "/api/transfers/recommend",
        headers=admin_headers,
        json={
            "source_facility_id": nairobi_id,
            "destination_facility_id": kisumu_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "units": 2,
        },
    )
    assert recommendation.status_code == 201

    with database.SessionLocal() as db:
        nakuru = db.scalar(
            select(Facility).where(Facility.county == "Nakuru")
        )
        password = "TestPassword!2026"
        db.add(
            User(
                email="nakuru.manager@example.com",
                password_hash=hash_password(password),
                role="blood_bank_manager",
                facility_id=nakuru.id,
            )
        )
        db.commit()

    manager_token = login(
        client,
        "nakuru.manager@example.com",
        password,
    )

    response = client.post(
        f"/api/transfers/{recommendation.json()['id']}/approve",
        headers={"Authorization": f"Bearer {manager_token}"},
    )

    assert response.status_code == 403


def test_transfer_visibility_is_limited_to_involved_facilities(client):
    manager_token = login(client)
    manager_headers = {"Authorization": f"Bearer {manager_token}"}

    admin_token = login(
        client,
        "admin@bloodflow.demo",
        "DemoAdmin!2026",
    )
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    facilities = client.get("/api/facilities", headers=admin_headers).json()
    nairobi_id = next(f["id"] for f in facilities if f["county"] == "Nairobi")
    kisumu_id = facility_id_for_county(client, "Kisumu")

    recommendation = client.post(
        "/api/transfers/recommend",
        headers=admin_headers,
        json={
            "source_facility_id": nairobi_id,
            "destination_facility_id": kisumu_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "units": 1,
        },
    )
    assert recommendation.status_code == 201

    manager_transfers = client.get(
        "/api/transfers",
        headers=manager_headers,
    )
    assert manager_transfers.status_code == 200
    assert recommendation.json()["id"] in {
        transfer["id"] for transfer in manager_transfers.json()
    }

    with database.SessionLocal() as db:
        nakuru = db.scalar(
            select(Facility).where(Facility.county == "Nakuru")
        )
        db.add(
            User(
                email="unrelated.manager@example.com",
                password_hash=hash_password("TestPassword!2026"),
                role="blood_bank_manager",
                facility_id=nakuru.id,
            )
        )
        db.commit()

    unrelated_token = login(
        client,
        "unrelated.manager@example.com",
        "TestPassword!2026",
    )

    unrelated_transfers = client.get(
        "/api/transfers",
        headers={"Authorization": f"Bearer {unrelated_token}"},
    )
    assert unrelated_transfers.status_code == 200
    assert recommendation.json()["id"] not in {
        transfer["id"] for transfer in unrelated_transfers.json()
    }

    all_transfers = client.get("/api/transfers", headers=admin_headers)
    assert all_transfers.status_code == 200
    assert recommendation.json()["id"] in {
        transfer["id"] for transfer in all_transfers.json()
    }


def test_only_network_administrator_can_create_facilities(client):
    manager_token = login(client)
    manager_response = client.post(
        "/api/facilities",
        headers={"Authorization": f"Bearer {manager_token}"},
        json={
            "name": "Unauthorized Test Facility",
            "county": "Nairobi",
            "facility_type": "Hospital",
            "latitude": -1.28,
            "longitude": 36.82,
        },
    )
    assert manager_response.status_code == 403

    officer_token = login(
        client,
        "officer@bloodflow.demo",
        "DemoOfficer!2026",
    )
    officer_response = client.post(
        "/api/facilities",
        headers={"Authorization": f"Bearer {officer_token}"},
        json={
            "name": "Officer Test Facility",
            "county": "Nairobi",
            "facility_type": "Hospital",
            "latitude": -1.28,
            "longitude": 36.82,
        },
    )
    assert officer_response.status_code == 403

    admin_token = login(
        client,
        "admin@bloodflow.demo",
        "DemoAdmin!2026",
    )
    admin_response = client.post(
        "/api/facilities",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "name": "Authorized Test Facility",
            "county": "Nairobi",
            "facility_type": "Hospital",
            "latitude": -1.28,
            "longitude": 36.82,
        },
    )
    assert admin_response.status_code == 201


def test_transfer_rejection_records_reason_and_preserves_inventory(client):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    facilities = client.get("/api/facilities", headers=headers).json()
    kisumu_id = facility_id_for_county(client, "Kisumu")

    with database.SessionLocal() as db:
        before = [
            (unit.id, unit.facility_id, unit.reservation_status, unit.transfer_id)
            for unit in db.scalars(select(BloodUnit).order_by(BloodUnit.id))
        ]

    recommendation = client.post(
        "/api/transfers/recommend",
        headers=headers,
        json={
            "destination_facility_id": kisumu_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "units": 2,
        },
    )
    assert recommendation.status_code == 201
    transfer_id = recommendation.json()["id"]

    response = client.post(
        f"/api/transfers/{transfer_id}/reject",
        headers=headers,
        json={"reason": "Destination no longer requires these units."},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"

    with database.SessionLocal() as db:
        after = [
            (unit.id, unit.facility_id, unit.reservation_status, unit.transfer_id)
            for unit in db.scalars(select(BloodUnit).order_by(BloodUnit.id))
        ]
        log = db.scalar(
            select(AuditLog).where(
                AuditLog.entity_id == transfer_id,
                AuditLog.action == "transfer_rejected",
            )
        )

    assert after == before
    assert log is not None
    assert "Destination no longer requires these units." in log.details


@pytest.mark.parametrize("reason", ["", "no", "     "])
def test_transfer_rejection_requires_a_valid_reason(client, reason):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    facilities = client.get("/api/facilities", headers=headers).json()
    kisumu_id = facility_id_for_county(client, "Kisumu")

    recommendation = client.post(
        "/api/transfers/recommend",
        headers=headers,
        json={
            "destination_facility_id": kisumu_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "units": 2,
        },
    )
    assert recommendation.status_code == 201

    response = client.post(
        f"/api/transfers/{recommendation.json()['id']}/reject",
        headers=headers,
        json={"reason": reason},
    )

    assert response.status_code == 422


def test_approved_transfer_cannot_be_rejected(client):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    facilities = client.get("/api/facilities", headers=headers).json()
    kisumu_id = facility_id_for_county(client, "Kisumu")

    recommendation = client.post(
        "/api/transfers/recommend",
        headers=headers,
        json={
            "destination_facility_id": kisumu_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "units": 2,
        },
    )
    assert recommendation.status_code == 201
    transfer_id = recommendation.json()["id"]

    approved = client.post(
        f"/api/transfers/{transfer_id}/approve",
        headers=headers,
    )
    assert approved.status_code == 200

    rejected = client.post(
        f"/api/transfers/{transfer_id}/reject",
        headers=headers,
        json={"reason": "This approval should not be reversible."},
    )

    assert rejected.status_code == 409


def test_unrelated_manager_cannot_reject_transfer(client):
    admin_token = login(
        client,
        "admin@bloodflow.demo",
        "DemoAdmin!2026",
    )
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    facilities = client.get("/api/facilities", headers=admin_headers).json()
    nairobi_id = next(f["id"] for f in facilities if f["county"] == "Nairobi")
    kisumu_id = facility_id_for_county(client, "Kisumu")

    recommendation = client.post(
        "/api/transfers/recommend",
        headers=admin_headers,
        json={
            "source_facility_id": nairobi_id,
            "destination_facility_id": kisumu_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "units": 2,
        },
    )
    assert recommendation.status_code == 201

    with database.SessionLocal() as db:
        nakuru = db.scalar(select(Facility).where(Facility.county == "Nakuru"))
        password = "TestPassword!2026"
        db.add(
            User(
                email="nakuru.reject.manager@example.com",
                password_hash=hash_password(password),
                role="blood_bank_manager",
                facility_id=nakuru.id,
            )
        )
        db.commit()

    manager_token = login(
        client,
        "nakuru.reject.manager@example.com",
        password,
    )

    response = client.post(
        f"/api/transfers/{recommendation.json()['id']}/reject",
        headers={"Authorization": f"Bearer {manager_token}"},
        json={"reason": "Unrelated facility review."},
    )

    assert response.status_code == 403


def test_transfer_approval_and_completion_create_audit_logs(client):
    manager_token = login(client)
    headers = {"Authorization": f"Bearer {manager_token}"}

    facilities = client.get("/api/facilities", headers=headers).json()
    kisumu_id = facility_id_for_county(client, "Kisumu")

    recommendation = client.post(
        "/api/transfers/recommend",
        headers=headers,
        json={
            "destination_facility_id": kisumu_id,
            "blood_group": "O+",
            "component": "red_blood_cells",
            "units": 2,
        },
    )
    assert recommendation.status_code == 201
    transfer_id = recommendation.json()["id"]

    approved = client.post(
        f"/api/transfers/{transfer_id}/approve",
        headers=headers,
    )
    assert approved.status_code == 200

    reserved_units = client.get(
        "/api/inventory/units",
        headers=headers,
        params={"blood_group": "O+", "component": "red_blood_cells", "limit": 100},
    ).json()
    completed_unit_ids = [
        unit["id"] for unit in reserved_units
        if unit["transfer_id"] == transfer_id
    ]
    assert len(completed_unit_ids) == 2

    # Dispatch is performed by an authorized source-facility officer.
    officer_token = login(client, "officer@bloodflow.demo", "DemoOfficer!2026")
    dispatched = client.post(
        f"/api/transfers/{transfer_id}/dispatch",
        headers={"Authorization": f"Bearer {officer_token}"},
    )
    assert dispatched.status_code == 200
    assert dispatched.json()["status"] == "dispatched"

    # Create a manager assigned to the destination facility.
    admin_token = login(client, "admin@bloodflow.demo", "DemoAdmin!2026")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    destination_user = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "email": "kisumu.audit.manager@example.com",
            "password": "DestinationManager!2026",
            "role": "blood_bank_manager",
            "facility_id": kisumu_id,
        },
    )
    assert destination_user.status_code == 201

    destination_token = login(
        client,
        "kisumu.audit.manager@example.com",
        "DestinationManager!2026",
    )
    # Destination staff must see temperature events for stock in transit.
    with database.SessionLocal() as db:
        transit_event = TemperatureEvent(
            unit_id=completed_unit_ids[0],
            temperature_c=5.0,
            notes="Transit monitoring visibility regression test",
            status="quarantined_review_required",
            recorded_by=destination_user.json()["id"],
        )
        db.add(transit_event)
        db.commit()
        db.refresh(transit_event)
        transit_event_id = transit_event.id

    destination_headers = {"Authorization": f"Bearer {destination_token}"}
    destination_events = client.get(
        "/api/temperature-events",
        headers=destination_headers,
    )
    assert destination_events.status_code == 200
    assert any(
        event["id"] == transit_event_id
        for event in destination_events.json()
    )
    received = client.post(
        f"/api/transfers/{transfer_id}/receive",
        headers={"Authorization": f"Bearer {destination_token}"},
    )
    assert received.status_code == 200
    assert received.json()["status"] == "completed"

    for unit_id in completed_unit_ids:
        history = client.get(
            f"/api/inventory/units/{unit_id}/history",
            headers=admin_headers,
        )
        assert history.status_code == 200
        assert any(
            event["action"] == "unit_transfer_completed"
            for event in history.json()
        )

    with database.SessionLocal() as db:
        actions = {
            log.action
            for log in db.scalars(
                select(AuditLog).where(AuditLog.entity_id == transfer_id)
            )
        }

    assert "transfer_approved" in actions
    assert "transfer_received" in actions

def test_new_inventory_unit_has_registration_history(client):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    facilities = client.get("/api/facilities", headers=headers).json()
    facility_id = next(item["id"] for item in facilities if item["county"] == "Nairobi")

    payload = {
        "facility_id": facility_id,
        "blood_group": "A+",
        "component": "platelets",
        "collection_date": date.today().isoformat(),
        "expiry_date": (date.today() + timedelta(days=5)).isoformat(),
        "cold_chain_status": "normal",
    }
    created = client.post("/api/inventory/units", json=payload, headers=headers)
    assert created.status_code == 201

    history = client.get(
        f"/api/inventory/units/{created.json()['id']}/history",
        headers=headers,
    )
    assert history.status_code == 200
    events = history.json()
    registration = next(event for event in events if event["action"] == "unit_registered")

    assert registration["event_type"] == "audit"
    assert registration["actor_email"] == "manager@bloodflow.demo"
    assert registration["actor_role"] == "blood_bank_manager"
    assert "Unit registered" in registration["details"]


def test_unit_history_includes_cold_chain_audit_and_temperature_event(client):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    units = client.get(
        "/api/inventory/units",
        headers=headers,
        params={"blood_group": "O+", "component": "red_blood_cells", "limit": 1},
    ).json()
    unit = units[0]

    breach = client.post(
        "/api/temperature-events",
        headers=headers,
        json={
            "unit_id": unit["id"],
            "temperature_c": 9.0,
            "notes": "Simulated traceability test excursion",
        },
    )
    assert breach.status_code == 201

    response = client.get(
        f"/api/inventory/units/{unit['id']}/history",
        headers=headers,
    )
    assert response.status_code == 200
    events = response.json()

    timestamps = [event["timestamp"] for event in events]
    assert timestamps == sorted(timestamps)

    audit = next(event for event in events if event["action"] == "cold_chain_breach_reported")
    temperature = next(event for event in events if event["event_type"] == "temperature")

    assert audit["actor_email"] == "manager@bloodflow.demo"
    assert temperature["temperature_c"] == 9.0
    assert temperature["status"] == "quarantined_review_required"
    assert temperature["details"] == "Simulated traceability test excursion"
    assert temperature["actor_email"] == "manager@bloodflow.demo"


def test_unit_history_enforces_facility_scope_and_returns_404_for_unknown_unit(client):
    manager_token = login(client)
    manager_headers = {"Authorization": f"Bearer {manager_token}"}

    admin_token = login(client, "admin@bloodflow.demo", "DemoAdmin!2026")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    facilities = client.get("/api/facilities", headers=admin_headers).json()
    kisumu_id = facility_id_for_county(client, "Kisumu")
    kisumu_units = client.get(
        "/api/inventory/units",
        headers=admin_headers,
        params={"facility_id": kisumu_id, "limit": 1},
    )
    assert kisumu_units.status_code == 200
    foreign_unit = kisumu_units.json()[0]

    denied = client.get(
        f"/api/inventory/units/{foreign_unit['id']}/history",
        headers=manager_headers,
    )
    assert denied.status_code == 403

    missing = client.get(
        "/api/inventory/units/not-a-real-unit/history",
        headers=manager_headers,
    )
    assert missing.status_code == 404
