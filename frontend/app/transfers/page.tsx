"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { AppShell, type AppFacility } from "@/components/dashboard/AppShell";
import { api, getToken } from "@/lib/api";

type User = {
  email: string;
  role: string;
  facility_id: string | null;
};

type Facility = AppFacility;

type Transfer = {
  id: string;
  source_facility_id: string;
  destination_facility_id: string;
  blood_group: string;
  component: string;
  units: number;
  status: string;
  reason?: string | null;
};

const bloodGroups = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"];

const components = [
  { value: "whole_blood", label: "Whole blood" },
  { value: "red_blood_cells", label: "Red blood cells" },
  { value: "platelets", label: "Platelets" },
  { value: "plasma", label: "Plasma" },
];

const recommendationRoles = [
  "network_administrator",
  "blood_bank_manager",
  "hospital_inventory_officer",
];
const transferMovementRoles = [
  "blood_bank_manager",
  "hospital_inventory_officer",
];

function componentLabel(value: string) {
  return components.find((item) => item.value === value)?.label ?? value.replaceAll("_", " ");
}

function statusClass(status: string) {
  if (status === "completed") return "status-good";
  if (status === "blocked" || status === "rejected") return "status-danger";
  return "status-neutral";
}

export default function TransfersPage() {
  const router = useRouter();

  const [user, setUser] = useState<User | null>(null);
  const [facilities, setFacilities] = useState<Facility[]>([]);
  const [transfers, setTransfers] = useState<Transfer[]>([]);
  const [sourceFacilityId, setSourceFacilityId] = useState("");
  const [destinationFacilityId, setDestinationFacilityId] = useState("");
  const [bloodGroup, setBloodGroup] = useState("O+");
  const [component, setComponent] = useState("red_blood_cells");
  const [units, setUnits] = useState("3");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [busyTransferId, setBusyTransferId] = useState("");
  const [error, setError] = useState("");
  const [formMessage, setFormMessage] = useState("");

  const isNetworkAdmin = user?.role === "network_administrator";
  const canRecommend = recommendationRoles.includes(user?.role ?? "");

  const facilityNames = useMemo(
    () => new Map(facilities.map((facility) => [facility.id, facility.name])),
    [facilities],
  );

  const availableDestinations = useMemo(
    () => facilities.filter((facility) => facility.id !== (
      isNetworkAdmin ? sourceFacilityId : user?.facility_id
    )),
    [facilities, isNetworkAdmin, sourceFacilityId, user?.facility_id],
  );

  const loadData = useCallback(async () => {
    setLoading(true);
    setError("");

    try {
      const [nextFacilities, nextTransfers] = await Promise.all([
        api<Facility[]>("/api/facilities"),
        api<Transfer[]>("/api/transfers"),
      ]);

      setFacilities(nextFacilities);
      setTransfers(nextTransfers);

      setSourceFacilityId((current) => {
        if (current && nextFacilities.some((facility) => facility.id === current)) {
          return current;
        }
        return user?.facility_id ?? nextFacilities[0]?.id ?? "";
      });

      setDestinationFacilityId((current) => {
        if (
          current &&
          nextFacilities.some((facility) => facility.id === current) &&
          current !== (user?.facility_id ?? "")
        ) {
          return current;
        }
        return nextFacilities.find(
          (facility) => facility.id !== (user?.facility_id ?? ""),
        )?.id ?? "";
      });
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "Could not load transfer data.";
      if (message.toLowerCase().includes("bearer token")) {
        router.replace("/login");
      } else {
        setError(message);
      }
    } finally {
      setLoading(false);
    }
  }, [router, user?.facility_id]);

  useEffect(() => {
    if (!getToken()) {
      router.replace("/login");
      return;
    }

    try {
      const currentUser = JSON.parse(
        window.localStorage.getItem("bloodflow_user") ?? "null",
      ) as User | null;

      if (!currentUser) {
        router.replace("/login");
        return;
      }

      setUser(currentUser);
      setSourceFacilityId(currentUser.facility_id ?? "");
    } catch {
      router.replace("/login");
    }
  }, [router]);

  useEffect(() => {
    if (user) void loadData();
  }, [user, loadData]);

  async function createRecommendation(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setError("");
    setFormMessage("");

    const quantity = Number(units);
    const sourceId = isNetworkAdmin ? sourceFacilityId : user?.facility_id;

    if (!sourceId) {
      setError("Your account needs an assigned source facility before it can recommend a transfer.");
      setSaving(false);
      return;
    }

    if (!destinationFacilityId || destinationFacilityId === sourceId) {
      setError("Choose a destination facility different from the source.");
      setSaving(false);
      return;
    }

    if (!Number.isInteger(quantity) || quantity < 1 || quantity > 500) {
      setError("Enter a whole number of units between 1 and 500.");
      setSaving(false);
      return;
    }

    try {
      await api<Transfer>("/api/transfers/recommend", {
        method: "POST",
        body: JSON.stringify({
          ...(isNetworkAdmin ? { source_facility_id: sourceId } : {}),
          destination_facility_id: destinationFacilityId,
          blood_group: bloodGroup,
          component,
          units: quantity,
        }),
      });

      setFormMessage("Recommendation submitted. It will appear below for review.");
      await loadData();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not create the recommendation.");
    } finally {
      setSaving(false);
    }
  }

  async function updateTransfer(
    transfer: Transfer,
    action: "approve" | "dispatch" | "receive",
  ) {
    const actionLabels = {
      approve: "approve and reserve stock for",
      dispatch: "record dispatch of",
      receive: "confirm receipt of",
    };
    const actionLabel = actionLabels[action];

    if (!window.confirm(`Are you sure you want to ${actionLabel} this transfer?`)) {
      return;
    }

    setBusyTransferId(transfer.id);
    setError("");
    setFormMessage("");

    try {
      await api<Transfer>(`/api/transfers/${transfer.id}/${action}`, {
        method: "POST",
      });

      const successMessages = {
        approve: "Transfer approved. Eligible stock has been reserved.",
        dispatch: "Dispatch recorded. Stock remains linked to the transfer in transit.",
        receive: "Receipt confirmed. Stock has been assigned to the destination facility.",
      };
      setFormMessage(successMessages[action]);
      await loadData();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : `Could not ${action} this transfer.`);
    } finally {
      setBusyTransferId("");
    }
  }

  async function rejectTransfer(transfer: Transfer) {
    const enteredReason = window.prompt(
      "Enter the reason for rejecting this transfer (5 to 450 characters):",
    );

    if (enteredReason === null) return;

    const reason = enteredReason.trim();

    if (reason.length < 5 || reason.length > 450) {
      setError("Rejection reason must contain 5 to 450 non-whitespace characters.");
      return;
    }

    if (!window.confirm("Reject this transfer recommendation?")) return;

    setBusyTransferId(transfer.id);
    setError("");
    setFormMessage("");

    try {
      await api<Transfer>(`/api/transfers/${transfer.id}/reject`, {
        method: "POST",
        body: JSON.stringify({ reason }),
      });

      setFormMessage("Transfer rejected. The reason has been recorded in the audit log.");
      await loadData();
    } catch (reason) {
      setError(
        reason instanceof Error ? reason.message : "Could not reject this transfer.",
      );
    } finally {
      setBusyTransferId("");
    }
  }

  return (
    <AppShell
      activeHref="/transfers"
      allowAllFacilities
      facilities={facilities}
      title="Transfers"
      user={user ?? { email: "Loading", role: "member" }}
    >
      <div className="inventory-page">
        <header className="inventory-page-intro">
          <div>
            <p className="inventory-lede">
              Review inter-facility blood product recommendations and record approved movements.
            </p>
            <span className="badge">
              <span className="status-dot" /> HUMAN-REVIEWED WORKFLOW
            </span>
          </div>
          <div className="toolbar">
            <button className="button" disabled={loading} onClick={() => void loadData()} type="button">
              Refresh
            </button>
          </div>
        </header>

        <div className="inventory-safety">
          <span>i</span>
          <div>
            <strong>Recommendations do not move blood units.</strong>{" "}
            The source manager approves and reserves eligible stock. Authorized source
            staff record dispatch, then authorized destination staff confirm receipt.
            Confirm compatibility, handling and logistics with qualified personnel
            before any physical movement.
          </div>
        </div>

        {error && <div className="inventory-error" role="alert">{error}</div>}
        {formMessage && <div className="notice" role="status">{formMessage}</div>}

        {canRecommend && (
          <section className="card" style={{ padding: 20, marginBottom: 18 }}>
            <div className="inventory-heading" style={{ padding: "0 0 16px" }}>
              <div>
                <h2 className="card-title">Create transfer recommendation</h2>
                <p className="card-subtitle">
                  The backend checks projected shortage and eligible surplus before creating a recommendation.
                </p>
              </div>
            </div>

            <form onSubmit={createRecommendation}>
              <div className="unit-form-row">
                {isNetworkAdmin && (
                  <label className="field">
                    Source facility
                    <select
                      required
                      value={sourceFacilityId}
                      onChange={(event) => setSourceFacilityId(event.target.value)}
                    >
                      <option value="">Choose source facility</option>
                      {facilities.map((facility) => (
                        <option key={facility.id} value={facility.id}>
                          {facility.name} — {facility.county}
                        </option>
                      ))}
                    </select>
                  </label>
                )}

                {!isNetworkAdmin && (
                  <label className="field">
                    Source facility
                    <input
                      readOnly
                      value={
                        facilities.find((facility) => facility.id === user?.facility_id)?.name ??
                        "Your assigned facility"
                      }
                    />
                  </label>
                )}

                <label className="field">
                  Destination facility
                  <select
                    required
                    value={destinationFacilityId}
                    onChange={(event) => setDestinationFacilityId(event.target.value)}
                  >
                    <option value="">Choose destination facility</option>
                    {availableDestinations.map((facility) => (
                      <option key={facility.id} value={facility.id}>
                        {facility.name} — {facility.county}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="field">
                  Blood group
                  <select value={bloodGroup} onChange={(event) => setBloodGroup(event.target.value)}>
                    {bloodGroups.map((group) => <option key={group}>{group}</option>)}
                  </select>
                </label>

                <label className="field">
                  Component
                  <select value={component} onChange={(event) => setComponent(event.target.value)}>
                    {components.map((item) => (
                      <option key={item.value} value={item.value}>{item.label}</option>
                    ))}
                  </select>
                </label>

                <label className="field">
                  Number of units
                  <input
                    type="number"
                    min="1"
                    max="500"
                    step="1"
                    required
                    value={units}
                    onChange={(event) => setUnits(event.target.value)}
                  />
                </label>
              </div>

              <div className="toolbar" style={{ marginTop: 18 }}>
                <button
                  className="button primary"
                  disabled={saving || loading || !facilities.length}
                  type="submit"
                >
                  {saving ? "Submitting..." : "Check and recommend transfer"}
                </button>
              </div>
            </form>
          </section>
        )}

        {!canRecommend && (
          <div className="notice">
            Your role can view transfer records but cannot create recommendations.
          </div>
        )}

        <section className="card inventory-card">
          <div className="inventory-heading">
            <div>
              <h2 className="card-title">Transfer records</h2>
              <p className="card-subtitle">
                {transfers.length} records available to your account
              </p>
            </div>
          </div>

          <div className="table-wrap inventory-table-wrap">
            <table className="inventory-table">
              <thead>
                <tr>
                  <th>Route</th>
                  <th>Blood product</th>
                  <th>Units</th>
                  <th>Status</th>
                  <th>Reason</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {loading && (
                  <tr><td className="inventory-empty" colSpan={6}>Loading transfer records...</td></tr>
                )}

                {!loading && transfers.map((transfer) => (
                  <tr key={transfer.id}>
                    <td>
                      <strong className="facility-cell">
                        {facilityNames.get(transfer.source_facility_id) ?? "Source facility"}
                      </strong>
                      <div style={{ color: "#8292a8", margin: "5px 0" }}>to</div>
                      <strong className="facility-cell">
                        {facilityNames.get(transfer.destination_facility_id) ?? "Destination facility"}
                      </strong>
                    </td>
                    <td>
                      <span className="group-badge">{transfer.blood_group}</span>
                      <span className="product-name">{componentLabel(transfer.component)}</span>
                    </td>
                    <td>{transfer.units}</td>
                    <td>
                      <span className={`status-tag ${statusClass(transfer.status)}`}>
                        <span />
                        {transfer.status.replaceAll("_", " ")}
                      </span>
                    </td>
                    <td>{transfer.reason || "—"}</td>
                    <td>
                      <div className="toolbar">
                        {user?.role === "blood_bank_manager" &&
                          user.facility_id === transfer.source_facility_id &&
                          transfer.status === "recommended" && (
                            <>
                              <button
                                className="button primary"
                                disabled={busyTransferId === transfer.id}
                                onClick={() => void updateTransfer(transfer, "approve")}
                                type="button"
                              >
                                {busyTransferId === transfer.id ? "Working..." : "Approve"}
                              </button>
                              <button
                                className="button"
                                disabled={busyTransferId === transfer.id}
                                onClick={() => void rejectTransfer(transfer)}
                                type="button"
                              >
                                Reject
                              </button>
                            </>
                          )}

                        {transferMovementRoles.includes(user?.role ?? "") &&
                          user?.facility_id === transfer.source_facility_id &&
                          transfer.status === "approved" && (
                            <button
                              className="button primary"
                              disabled={busyTransferId === transfer.id}
                              onClick={() => void updateTransfer(transfer, "dispatch")}
                              type="button"
                            >
                              {busyTransferId === transfer.id ? "Working..." : "Record dispatch"}
                            </button>
                          )}

                        {transferMovementRoles.includes(user?.role ?? "") &&
                          user?.facility_id === transfer.destination_facility_id &&
                          transfer.status === "dispatched" && (
                            <button
                              className="button primary"
                              disabled={busyTransferId === transfer.id}
                              onClick={() => void updateTransfer(transfer, "receive")}
                              type="button"
                            >
                              {busyTransferId === transfer.id ? "Working..." : "Confirm receipt"}
                            </button>
                          )}

                        {!(
                          (
                            user?.role === "blood_bank_manager" &&
                            user.facility_id === transfer.source_facility_id &&
                            transfer.status === "recommended"
                          ) ||
                          (
                            transferMovementRoles.includes(user?.role ?? "") &&
                            user?.facility_id === transfer.source_facility_id &&
                            transfer.status === "approved"
                          ) ||
                          (
                            transferMovementRoles.includes(user?.role ?? "") &&
                            user?.facility_id === transfer.destination_facility_id &&
                            transfer.status === "dispatched"
                          )
                        ) && (
                          <span style={{ color: "#8292a8" }}>No action</span>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}

                {!loading && transfers.length === 0 && (
                  <tr>
                    <td className="inventory-empty" colSpan={6}>
                      No transfer records are available yet. Create a recommendation when a projected shortage and eligible source stock justify one.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>

        <p className="inventory-footnote">
          BloodFlow AI provides synthetic decision support. A recommendation is not a clinical
          compatibility determination, dispatch instruction or confirmation of physical delivery.
        </p>
      </div>
    </AppShell>
  );
}
