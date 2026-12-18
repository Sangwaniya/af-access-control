import React, { useMemo, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { RegistryClient } from "../api/registryClient";
import { LookupResult, Verdict } from "../api/registrySchema";
import { VehicleRecord } from "../components/VehicleRecord";
import { useUiStore } from "../state/uiStore";

const lookupClient = new RegistryClient();

export function HistoryPage(): React.ReactElement {
  const { history, detailLevel, expiringSoonDays, registryUrl, apiToken, gateId, gateName, gateDirection } = useUiStore();
  const [plateInput, setPlateInput] = useState("");
  const [checking, setChecking] = useState(false);
  const [lookupError, setLookupError] = useState("");
  const [lookupResult, setLookupResult] = useState<LookupResult | null>(null);
  const [recentChecks, setRecentChecks] = useState<string[]>([]);

  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<"ALL" | "TODAY" | Verdict>("ALL");
  const [selected, setSelected] = useState<LookupResult | null>(null);

  const runCheckVehicle = async (rawPlate?: string): Promise<void> => {
    const clean = (rawPlate ?? plateInput).toUpperCase().replace(/[\s-]+/g, "");
    if (!clean) return;
    setPlateInput(clean);
    setChecking(true);
    setLookupError("");
    try {
      let res: LookupResult;
      if (registryUrl.startsWith("/api/v1/vehicle-lookup")) {
        const r = await fetch(`/api/v1/vehicle-lookup?plate=${encodeURIComponent(clean)}`);
        if (!r.ok) {
          res = {
            plate: clean,
            verdict: "ERROR",
            reasons: [{ code: `HTTP_${r.status}`, text: "Could not reach the vehicle registry. Try again." }],
            documents: [],
            checkedAt: new Date().toISOString(),
            source: "api",
          };
        } else {
          const data = (await r.json()) as Record<string, unknown>;
          if (data.api_unavailable) {
            res = {
              plate: clean,
              verdict: "ERROR",
              reasons: [{ code: "API_DOWN", text: "The vehicle registry could not be reached. Check the connection and try again." }],
              documents: [],
              checkedAt: new Date().toISOString(),
              source: "api",
            };
          } else if (!data.found) {
            setLookupResult(null);
            setLookupError("This plate was not found in the registry. Check the number and try again.");
            return;
          } else {
            const tier = String(data.alert_tier || "GREEN").toUpperCase();
            const halted = Boolean(data.is_blacklisted || data.sentry_halt_required);
            const isYellow = tier === "AMBER" || tier === "YELLOW";
            const verdict: Verdict = halted || tier === "RED" ? "DENIED" : isYellow ? "REVIEW" : "ALLOWED";
            const certs = Array.isArray(data.certificates) ? (data.certificates as Array<Record<string, unknown>>) : [];
            res = {
              plate: clean,
              verdict,
              reasons: [{
                code: String(data.primary_reason || verdict),
                text: String(data.blacklist_reason || (data.primary_reason === "COMPLIANT" ? "All documents are valid" : data.primary_reason) || "All documents are valid"),
              }],
              owner: data.owner ? { name: String(data.owner), rankOrDesignation: "", id: String(data.service_no || ""), unit: String(data.owner_pass_code || "") } : undefined,
              vehicle: data.vehicle_desc ? { make: String(data.vehicle_desc), model: "", colour: "", type: String(data.vehicle_category || "") } : undefined,
              pass: data.station_permit_no ? { id: String(data.station_permit_no), validFrom: "", validTo: String(data.permit_valid_until || "") } : undefined,
              presence: data.presence_state === "INSIDE" || data.presence_state === "OUTSIDE" ? data.presence_state : undefined,
              documents: certs.map((c) => ({
                kind: (String(c.doc_kind || "RC").replace("DL", "LICENCE").replace("STATION_PERMIT", "PERMIT") as "RC" | "LICENCE" | "INSURANCE" | "PUC" | "PERMIT"),
                validTo: String(c.expiry_date || ""),
                daysRemaining: typeof c.days_remaining === "number" ? c.days_remaining : undefined,
                status: String(c.tier || "").toUpperCase() === "RED"
                  ? "EXPIRED"
                  : (String(c.tier || "").toUpperCase() === "AMBER" || String(c.tier || "").toUpperCase() === "YELLOW")
                    ? "EXPIRING"
                    : "VALID",
              })),
              checkedAt: new Date().toISOString(),
              source: "api",
            };
          }
        }
      } else {
        res = await lookupClient.lookupPlate(clean, { baseUrl: registryUrl, token: apiToken });
      }
      setLookupResult({ ...res, gateId, gateName, gateDirection });
      setRecentChecks((prev) => [clean, ...prev.filter((p) => p !== clean)].slice(0, 5));
    } catch {
      setLookupError("Could not reach the vehicle registry. Check your connection and try again.");
    } finally {
      setChecking(false);
    }
  };

  const filtered = useMemo(() => {
    const q = query.trim().toUpperCase();
    const today = new Date().toISOString().slice(0, 10);
    return history.filter((item) => {
      if (q && !item.plate.toUpperCase().includes(q)) return false;
      if (filter === "TODAY" && !item.checkedAt.startsWith(today)) return false;
      if (filter !== "ALL" && filter !== "TODAY" && item.verdict !== filter) return false;
      return true;
    });
  }, [history, query, filter]);

  const exportCsv = (): void => {
    const header = "plate,verdict,gate,direction,entryTime,exitTime,reason,checkedAt\n";
    const rows = filtered
      .map(
        (r) =>
          `${r.plate},${r.verdict},"${r.gateName || r.gateId || gateName}",${r.gateDirection || gateDirection},${r.entryTime || ""},${r.exitTime || ""},"${r.reasons.map((x) => x.text).join("; ")}",${r.checkedAt}`,
      )
      .join("\n");
    const blob = new Blob([header + rows], { type: "text/csv;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "anpr-history.csv";
    a.click();
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {/* Independent Check a vehicle card */}
      <section className="card">
        <label htmlFor="check-vehicle-input" style={{ fontWeight: 700, fontSize: 18 }}>
          Check a vehicle
        </label>
        <div className="row">
          <input
            id="check-vehicle-input"
            style={{ flex: "1 1 280px" }}
            placeholder="Type a plate number, e.g. TN37DQ4318"
            value={plateInput}
            onChange={(e) => setPlateInput(e.target.value.toUpperCase().replace(/[\s-]+/g, ""))}
            onKeyDown={(e) => {
              if (e.key === "Enter") void runCheckVehicle();
            }}
          />
          <button type="button" className="btn" disabled={checking} onClick={() => void runCheckVehicle()}>
            {checking ? "Checking..." : "Check vehicle"}
          </button>
        </div>
        {recentChecks.length > 0 && (
          <div className="row">
            <span className="muted">Recent:</span>
            {recentChecks.map((p) => (
              <button key={p} type="button" className="btn btn-sec" onClick={() => void runCheckVehicle(p)}>
                {p}
              </button>
            ))}
          </div>
        )}
        {lookupError && <div role="alert" style={{ color: "var(--status-blocked-bg)", fontWeight: 600 }}>{lookupError}</div>}
        {lookupResult && (
          <VehicleRecord record={lookupResult} detailLevel={detailLevel} expiringSoonDays={expiringSoonDays} />
        )}
      </section>

      {/* Events log table (filters affect only this table) */}
      <section className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h2>Vehicle History</h2>
          <div className="row">
            <input
              aria-label="Search plate number"
              type="search"
              placeholder="Filter history by plate..."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <button type="button" className="btn btn-sec" onClick={exportCsv}>
              Export CSV
            </button>
          </div>
        </div>

        <div className="row">
          {(["ALL", "TODAY", "ALLOWED", "DENIED", "REVIEW"] as const).map((chip) => (
            <button
              key={chip}
              type="button"
              className={`nav-item ${filter === chip ? "active" : ""}`}
              onClick={() => setFilter(chip)}
            >
              {chip === "ALL" ? "All" : chip.charAt(0) + chip.slice(1).toLowerCase()}
            </button>
          ))}
        </div>

        {filtered.length === 0 ? (
          <div className="muted" style={{ padding: 24 }}>
            No vehicles yet. Start capture, or press Simulate a vehicle on the Gate screen.
          </div>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Plate</th>
                <th>Result</th>
                <th>Gate</th>
                <th>Owner and vehicle</th>
                <th>Entry time</th>
                <th>Exit time</th>
              </tr>
            </thead>
            <tbody>
              {filtered.slice(0, 100).map((item, idx) => (
                <tr key={`${item.plate}-${item.checkedAt}-${idx}`} style={{ cursor: "pointer" }} onClick={() => setSelected(item)}>
                  <td className="mono"><b>{item.plate}</b></td>
                  <td><b>{item.verdict}</b></td>
                  <td>{item.gateName || item.gateId || gateName} ({item.gateDirection === "EXIT" ? "Exit" : "Entry"})</td>
                  <td>
                    {detailLevel === "minimal"
                      ? "Details hidden"
                      : `${item.owner?.name ?? "Unknown owner"} • ${item.vehicle ? `${item.vehicle.make} ${item.vehicle.model}`.trim() : "Unknown vehicle"}`}
                  </td>
                  <td className="mono">{item.entryTime ? new Date(item.entryTime).toLocaleTimeString() : "—"}</td>
                  <td className="mono">{item.exitTime ? new Date(item.exitTime).toLocaleTimeString() : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        <Dialog.Root open={selected !== null} onOpenChange={(o) => !o && setSelected(null)}>
          <Dialog.Portal>
            <Dialog.Overlay className="dialog-overlay" />
            <Dialog.Content className="dialog-content">
              <Dialog.Title>{selected?.plate ?? ""}</Dialog.Title>
              {selected && (
                <VehicleRecord
                  record={selected}
                  detailLevel={detailLevel}
                  expiringSoonDays={expiringSoonDays}
                  gateLabel={`${selected.gateName || selected.gateId || gateName} • ${(selected.gateDirection || gateDirection) === "EXIT" ? "Exit" : "Entry"}`}
                />
              )}
              <Dialog.Close asChild>
                <button type="button" className="btn">Close</button>
              </Dialog.Close>
            </Dialog.Content>
          </Dialog.Portal>
        </Dialog.Root>
      </section>
    </div>
  );
}
