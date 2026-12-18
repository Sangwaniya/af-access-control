import { VehicleDocument } from "../api/registrySchema";

const MONTHS_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function parseYmd(isoDate: string | null | undefined): { y: number; m: number; d: number } | null {
  if (!isoDate) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(isoDate.trim());
  if (!match) return null;
  const y = Number(match[1]);
  const m = Number(match[2]);
  const d = Number(match[3]);
  if (m < 1 || m > 12 || d < 1 || d > 31) return null;
  return { y, m, d };
}

export function todayInIstYmd(now: Date = new Date()): { y: number; m: number; d: number } {
  const istStr = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(now);
  const parsed = parseYmd(istStr);
  return parsed ?? { y: now.getUTCFullYear(), m: now.getUTCMonth() + 1, d: now.getUTCDate() };
}

export function formatDateHuman(isoDate: string | null | undefined): string {
  const parsed = parseYmd(isoDate);
  if (!parsed) return "Not available";
  return `${parsed.d} ${MONTHS_SHORT[parsed.m - 1]} ${parsed.y}`;
}

export function diffDaysIst(isoDate: string | null | undefined, now: Date = new Date()): number | null {
  const target = parseYmd(isoDate);
  if (!target) return null;
  const cur = todayInIstYmd(now);
  const tUtc = Date.UTC(target.y, target.m - 1, target.d);
  const cUtc = Date.UTC(cur.y, cur.m - 1, cur.d);
  return Math.round((tUtc - cUtc) / 86_400_000);
}

export function formatTimeLeft(isoDate: string | null | undefined, now: Date = new Date()): string {
  const target = parseYmd(isoDate);
  if (!target) return "Not available";
  const cur = todayInIstYmd(now);
  const days = diffDaysIst(isoDate, now);
  if (days === null) return "Not available";
  if (days === 0) return "Expires today";
  if (days < 0) {
    const ago = Math.abs(days);
    return ago === 1 ? "Expired 1 day ago" : `Expired ${ago} days ago`;
  }
  if (days <= 45) {
    return days === 1 ? "1 day left" : `${days} days left`;
  }

  let totalMonths = (target.y - cur.y) * 12 + (target.m - cur.m);
  if (target.d < cur.d) totalMonths -= 1;
  if (totalMonths <= 0) return `${days} days left`;

  const years = Math.floor(totalMonths / 12);
  const months = totalMonths % 12;
  const parts: string[] = [];
  if (years > 0) parts.push(years === 1 ? "1 year" : `${years} years`);
  if (months > 0) parts.push(months === 1 ? "1 month" : `${months} months`);
  return `${parts.join(" ")} left`;
}

export type DocDisplayStatus = "Expired" | "Expiring soon" | "Valid" | "Exempt";

export function getDocumentDisplayStatus(
  doc: VehicleDocument,
  expiringSoonDays: number = 60,
  now: Date = new Date(),
): DocDisplayStatus {
  if (doc.status === "EXEMPT") return "Exempt";
  const d = diffDaysIst(doc.validTo, now);
  if (doc.status === "EXPIRED" || (d !== null && d < 0)) return "Expired";
  if (doc.status === "EXPIRING" || (d !== null && d <= expiringSoonDays)) return "Expiring soon";
  return "Valid";
}

export function sortDocumentsByUrgency(
  docs: VehicleDocument[],
  expiringSoonDays: number = 60,
  now: Date = new Date(),
): VehicleDocument[] {
  const rank = (doc: VehicleDocument): number => {
    const st = getDocumentDisplayStatus(doc, expiringSoonDays, now);
    if (st === "Expired") return 0;
    if (st === "Expiring soon") return 1;
    if (st === "Valid") return 2;
    return 3;
  };
  return [...docs].sort((a, b) => {
    const rDiff = rank(a) - rank(b);
    if (rDiff !== 0) return rDiff;
    const da = diffDaysIst(a.validTo, now) ?? Number.MAX_SAFE_INTEGER;
    const db = diffDaysIst(b.validTo, now) ?? Number.MAX_SAFE_INTEGER;
    return da - db;
  });
}
