const LABEL_MAP: Record<string, string> = {
  FOUR_WHEELER: "Four-wheeler",
  TWO_WHEELER: "Two-wheeler",
  THREE_WHEELER: "Three-wheeler",
  TRUCK: "Truck",
  BUS: "Bus",
  HEAVY_VEHICLE: "Heavy vehicle",
  PEDESTRIAN: "Pedestrian",
  PASS_COUNTER: "Pass counter",
  QRT_MOBILE: "QRT Mobile",
  G1_TRICHY: "Gate 1 (Trichy Road)",
  G2_MAIN: "Gate 2 (Main Gate)",
  G3_KADAMPADI: "Gate 3 (Kadampadi)",
  G4_KV_SCHOOL: "Gate 4 (KV School Gate)",
  G5_TECH: "Gate 5 (Technical Area Gate)",
  G6_WELFARE: "Gate 6 (Welfare / Domestic)",
  G7_TARANG: "Gate 7 (Tarang Shakti / Exercise Surge)",
  CIVILIAN_HSRP: "Civilian HSRP",
  BHARAT_SERIES: "Bharat Series (BH)",
  MILITARY_BROAD_ARROW: "Military Broad Arrow",
  SPECIAL_INSTITUTIONAL: "Special Institutional",
  ACCEPTED_IN: "Entry accepted",
  ACCEPTED_OUT: "Exit accepted",
  DUPLICATE_IGNORED: "Duplicate ignored (60s window)",
  YELLOW: "Expiring soon warning",
  INSIDE: "Inside the station",
  OUTSIDE: "Outside the station",
  STATION_PERMIT: "Station permit",
  PERMIT: "Station permit",
  RC: "Registration certificate (RC)",
  DL: "Driving licence",
  LICENCE: "Driving licence",
  INSURANCE: "Insurance",
  PUC: "Pollution certificate (PUC)",
  COMPLIANT: "All documents are valid",
  NON_COMPLIANT: "One or more documents are not valid",
  ACTIVE: "Active",
  INACTIVE: "Inactive",
  BLACKLISTED: "Blocked by station security",
  NOT_FOUND: "This plate was not in the registry. Check the number and try again.",
};

export function humanLabel(code: string | null | undefined, fallback = "Not available"): string {
  if (!code || !code.trim()) return fallback;
  const key = code.trim().toUpperCase();
  if (key in LABEL_MAP) {
    return LABEL_MAP[key];
  }
  console.warn(`[labels] Unmapped system code encountered: ${code}`);
  const spaced = code.trim().replace(/_/g, " ").toLowerCase();
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}
