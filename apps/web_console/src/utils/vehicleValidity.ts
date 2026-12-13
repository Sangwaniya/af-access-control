export interface VehicleCertificateDatesInput {
  rcExpiry?: string | null;
  dlExpiry?: string | null;
  insuranceExpiry?: string | null;
  pucExpiry?: string | null;
  exemptInsurance?: boolean;
  exemptPuc?: boolean;
  fallbackBaseDate?: string;
}

export interface MinVehiclePermitResult {
  date: string;
  sourceLabel: string | null;
}

function addDaysIsoLocal(baseIso: string, days: number): string {
  const parsed = /^\d{4}-\d{2}-\d{2}$/.test(baseIso)
    ? new Date(`${baseIso}T00:00:00Z`)
    : new Date();
  parsed.setUTCDate(parsed.getUTCDate() + days);
  return parsed.toISOString().slice(0, 10);
}

/**
 * Computes default vehicle permit expiry as the minimum filled (non-exempt)
 * certificate expiry across RC, DL, Insurance, and PUC.
 * Mirrors backend `resolve_default_vehicle_permit_until`.
 */
export function computeMinVehiclePermitDate(
  input: VehicleCertificateDatesInput
): MinVehiclePermitResult {
  const candidates: Array<{ label: string; date: string }> = [];
  const rc = (input.rcExpiry ?? "").trim().slice(0, 10);
  const dl = (input.dlExpiry ?? "").trim().slice(0, 10);
  const ins = (input.insuranceExpiry ?? "").trim().slice(0, 10);
  const puc = (input.pucExpiry ?? "").trim().slice(0, 10);

  if (/^\d{4}-\d{2}-\d{2}$/.test(rc)) {
    candidates.push({ label: "RC", date: rc });
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(dl)) {
    candidates.push({ label: "DL", date: dl });
  }
  if (!input.exemptInsurance && /^\d{4}-\d{2}-\d{2}$/.test(ins)) {
    candidates.push({ label: "Insurance", date: ins });
  }
  if (!input.exemptPuc && /^\d{4}-\d{2}-\d{2}$/.test(puc)) {
    candidates.push({ label: "PUC", date: puc });
  }

  if (candidates.length === 0) {
    const base =
      input.fallbackBaseDate && /^\d{4}-\d{2}-\d{2}$/.test(input.fallbackBaseDate)
        ? input.fallbackBaseDate
        : new Date().toISOString().slice(0, 10);
    return {
      date: addDaysIsoLocal(base, 365),
      sourceLabel: null,
    };
  }

  let minEntry = candidates[0]!;
  for (let idx = 1; idx < candidates.length; idx += 1) {
    const item = candidates[idx]!;
    if (item.date < minEntry.date) {
      minEntry = item;
    }
  }
  const tiedLabels = candidates
    .filter((c) => c.date === minEntry.date)
    .map((c) => c.label);

  return {
    date: minEntry.date,
    sourceLabel: tiedLabels.join(" / "),
  };
}
