"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { AppShell } from "@/components/dashboard/AppShell";
import { api, getToken } from "@/lib/api";

type Role =
  | "network_administrator"
  | "facility_administrator"
  | "blood_bank_manager"
  | "hospital_inventory_officer"
  | "read_only_analyst";

type User = {
  id: string;
  email: string;
  role: Role;
  facility_id: string | null;
};

type Facility = { id: string; name: string; county: string };
type UserDraft = { role: Role; facility_id: string };

const facilityRoles: Role[] = [
  "facility_administrator",
  "blood_bank_manager",
  "hospital_inventory_officer",
  "read_only_analyst",
];
const allRoles: Role[] = ["network_administrator", ...facilityRoles];

function roleLabel(role: Role): string {
  return role.replaceAll("_", " ");
}

function getStoredUser(): User | null {
  try {
    const user = JSON.parse(window.localStorage.getItem("bloodflow_user") ?? "null") as User | null;
    return user && typeof user.id === "string" && typeof user.email === "string" &&
      typeof user.role === "string" && (user.facility_id === null || typeof user.facility_id === "string")
      ? user
      : null;
  } catch {
    return null;
  }
}

export default function UsersPage() {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [facilities, setFacilities] = useState<Facility[]>([]);
  const [users, setUsers] = useState<User[]>([]);
  const [drafts, setDrafts] = useState<Record<string, UserDraft>>({});
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>("facility_administrator");
  const [facilityId, setFacilityId] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const canManageUsers = user?.role === "network_administrator" || user?.role === "facility_administrator";
  const availableRoles = useMemo(
    () => user?.role === "network_administrator" ? allRoles : facilityRoles,
    [user?.role],
  );
  const facilityNames = useMemo(
    () => new Map(facilities.map((facility) => [facility.id, `${facility.name} · ${facility.county}`])),
    [facilities],
  );

  const loadData = useCallback(async () => {
    const [nextFacilities, nextUsers] = await Promise.all([
      api<Facility[]>("/api/facilities"),
      api<User[]>("/api/users"),
    ]);
    setFacilities(nextFacilities);
    setUsers(nextUsers);
    setFacilityId((current) => current || nextFacilities[0]?.id || "");
    setDrafts(Object.fromEntries(
      nextUsers.map((item) => [item.id, { role: item.role, facility_id: item.facility_id ?? "" }]),
    ));
  }, []);

  useEffect(() => {
    if (!getToken()) {
      router.replace("/login");
      return;
    }
    const storedUser = getStoredUser();
    if (!storedUser) {
      window.localStorage.removeItem("bloodflow_token");
      window.localStorage.removeItem("bloodflow_user");
      router.replace("/login");
      return;
    }
    if (!["network_administrator", "facility_administrator"].includes(storedUser.role)) {
      router.replace("/dashboard");
      return;
    }
    setUser(storedUser);
    setRole(storedUser.role === "network_administrator" ? "facility_administrator" : "read_only_analyst");
    void loadData().catch((reason: unknown) => {
      setError(reason instanceof Error ? reason.message : "Could not load user assignments.");
    });
  }, [loadData, router]);

  function updateDraft(userId: string, key: keyof UserDraft, value: string) {
    const currentUser = users.find((item) => item.id === userId);
    if (!currentUser) return;
    setDrafts((current) => ({
      ...current,
      [userId]: {
        ...(current[userId] ?? { role: currentUser.role, facility_id: currentUser.facility_id ?? "" }),
        [key]: value,
      },
    }));
  }

  async function createUser(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api<User>("/api/users", {
        method: "POST",
        body: JSON.stringify({
          email,
          password,
          role,
          facility_id: role === "network_administrator" ? null : facilityId,
        }),
      });
      setEmail("");
      setPassword("");
      setNotice("User created and assigned to the selected role and facility.");
      try {
        await loadData();
      } catch (reason) {
        setError(reason instanceof Error
          ? `User was created, but the list could not be refreshed: ${reason.message}`
          : "User was created, but the list could not be refreshed.");
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not create user.");
    } finally {
      setBusy(false);
    }
  }

  async function saveUser(target: User) {
    const draft = drafts[target.id] ?? { role: target.role, facility_id: target.facility_id ?? "" };
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api<User>(`/api/users/${target.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          role: draft.role,
          facility_id: draft.role === "network_administrator" ? null : draft.facility_id,
        }),
      });
      setNotice(`Updated access for ${target.email}.`);
      try {
        await loadData();
      } catch (reason) {
        setError(reason instanceof Error
          ? `Access was updated, but the list could not be refreshed: ${reason.message}`
          : "Access was updated, but the list could not be refreshed.");
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not update user access.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AppShell
      activeHref="/users"
      title="User management"
      eyebrow="BloodFlow AI · Access administration"
      user={user ?? { email: "Loading", role: "facility_administrator" }}
    >
      {error && <div className="app-error" role="alert">{error}</div>}
      {notice && <div className="notice" role="status">{notice}</div>}
      <div className="notice">
        Facility administrators can manage users only within their assigned facility.
        Network administrators can assign access across the whole network.
      </div>

      <section className="card" style={{ padding: 20, marginTop: 16 }}>
        <h2>Add a user</h2>
        <p className="card-subtitle">Facility-bound roles can access data only for their assigned facility.</p>
        <form onSubmit={createUser}>
          <label className="field">
            Work email
            <input
              type="email"
              autoComplete="username"
              maxLength={254}
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </label>
          <label className="field">
            Temporary password
            <input
              type="password"
              autoComplete="new-password"
              minLength={12}
              maxLength={128}
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </label>
          <label className="field">
            Role
            <select value={role} onChange={(event) => setRole(event.target.value as Role)}>
              {availableRoles.map((option) => (
                <option key={option} value={option}>{roleLabel(option)}</option>
              ))}
            </select>
          </label>
          {role !== "network_administrator" && (
            <label className="field">
              Facility
              <select
                required
                disabled={!facilities.length || user?.role === "facility_administrator"}
                value={user?.role === "facility_administrator" ? user.facility_id ?? "" : facilityId}
                onChange={(event) => setFacilityId(event.target.value)}
              >
                <option value="">Select a facility</option>
                {facilities.map((facility) => (
                  <option key={facility.id} value={facility.id}>{facility.name} · {facility.county}</option>
                ))}
              </select>
            </label>
          )}
          <button className="button primary" disabled={busy || !canManageUsers} style={{ marginTop: 16 }} type="submit">
            {busy ? "Saving..." : "Add user"}
          </button>
        </form>
      </section>

      <section className="card table-wrap" style={{ marginTop: 20 }}>
        <h2 style={{ padding: "20px 20px 0" }}>Users and facility assignments</h2>
        <table>
          <thead>
            <tr><th>Email</th><th>Role</th><th>Facility</th><th>Access</th></tr>
          </thead>
          <tbody>
            {users.map((target) => {
              const draft = drafts[target.id] ?? { role: target.role, facility_id: target.facility_id ?? "" };
              const isCurrentUser = target.id === user?.id || target.email === user?.email;
              return (
                <tr key={target.id}>
                  <td>{target.email}{isCurrentUser ? " (you)" : ""}</td>
                  <td>
                    <select
                      aria-label={`Role for ${target.email}`}
                      disabled={busy || isCurrentUser}
                      value={draft.role}
                      onChange={(event) => updateDraft(target.id, "role", event.target.value)}
                    >
                      {availableRoles.map((option) => (
                        <option key={option} value={option}>{roleLabel(option)}</option>
                      ))}
                    </select>
                  </td>
                  <td>
                    {draft.role === "network_administrator" ? "Network-wide" : (
                      <select
                        aria-label={`Facility for ${target.email}`}
                        disabled={busy || isCurrentUser || user?.role === "facility_administrator"}
                        value={draft.facility_id}
                        onChange={(event) => updateDraft(target.id, "facility_id", event.target.value)}
                      >
                        <option value="">Select a facility</option>
                        {facilities.map((facility) => (
                          <option key={facility.id} value={facility.id}>{facilityNames.get(facility.id)}</option>
                        ))}
                      </select>
                    )}
                  </td>
                  <td>
                    <button
                      className="button"
                      disabled={busy || isCurrentUser || (
                        draft.role === target.role && draft.facility_id === (target.facility_id ?? "")
                      )}
                      onClick={() => void saveUser(target)}
                      type="button"
                    >
                      Save
                    </button>
                  </td>
                </tr>
              );
            })}
            {!users.length && (
              <tr><td colSpan={4}>No users are assigned to this facility yet.</td></tr>
            )}
          </tbody>
        </table>
      </section>
    </AppShell>
  );
}
