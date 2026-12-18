import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { humanLabel } from "../i18n/labels";
import { formatDateHuman, formatTimeLeft, sortDocumentsByUrgency } from "../utils/dateFormat";
import { VehicleRecord } from "../components/VehicleRecord";
import { LookupResult } from "../api/registrySchema";

describe("Label mapping, IST dates, urgency sort, and VehicleRecord", () => {
  it("maps system codes to plain words and logs warning for unmapped codes", () => {
    expect(humanLabel("FOUR_WHEELER")).toBe("Four-wheeler");
    expect(humanLabel("TWO_WHEELER")).toBe("Two-wheeler");
    expect(humanLabel("INSIDE")).toBe("Inside the station");
    expect(humanLabel("OUTSIDE")).toBe("Outside the station");
    expect(humanLabel("STATION_PERMIT")).toBe("Station permit");
    expect(humanLabel("RC")).toBe("Registration certificate (RC)");
    expect(humanLabel("DL")).toBe("Driving licence");
    expect(humanLabel("PUC")).toBe("Pollution certificate (PUC)");
    expect(humanLabel("COMPLIANT")).toBe("All documents are valid");

    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    expect(humanLabel("CUSTOM_PASS_TYPE")).toBe("Custom pass type");
    expect(warnSpy).toHaveBeenCalledOnce();
    warnSpy.mockRestore();
  });

  it("formats human dates and IST time-left across month/year/leap boundaries", () => {
    expect(formatDateHuman("2029-06-02")).toBe("2 Jun 2029");
    expect(formatDateHuman("")).toBe("Not available");

    const now = new Date("2026-12-15T06:00:00Z");
    expect(formatTimeLeft("2026-12-15", now)).toBe("Expires today");
    expect(formatTimeLeft("2026-12-03", now)).toBe("Expired 12 days ago");
    expect(formatTimeLeft("2027-01-04", now)).toBe("20 days left");
    expect(formatTimeLeft("2029-06-02", now)).toBe("2 years 5 months left");

    // Leap year check: 2028-02-29
    const leapNow = new Date("2028-02-28T06:00:00Z");
    expect(formatDateHuman("2028-02-29")).toBe("29 Feb 2028");
    expect(formatTimeLeft("2028-02-29", leapNow)).toBe("1 day left");
  });

  it("sorts documents by urgency: expired first, then soonest expiry", () => {
    const now = new Date("2026-12-15T06:00:00Z");
    const sorted = sortDocumentsByUrgency(
      [
        { kind: "RC", validTo: "2029-06-02", status: "VALID" },
        { kind: "PUC", validTo: "2027-01-10", status: "EXPIRING" },
        { kind: "PERMIT", validTo: "2026-11-30", status: "EXPIRED" },
      ],
      60,
      now,
    );
    expect(sorted.map((d) => d.kind)).toEqual(["PERMIT", "PUC", "RC"]);
  });

  it("renders VehicleRecord with no raw codes, no 900d, no GREEN, and Not available fallback", () => {
    const rec: LookupResult = {
      plate: "TN37DQ4318",
      verdict: "ALLOWED",
      reasons: [{ code: "COMPLIANT", text: "All documents are valid" }],
      owner: { name: "Vikramaditya Menon", rankOrDesignation: "Sqn Ldr", id: "", unit: "AF-SUL-100001" },
      vehicle: { make: "Mahindra", model: "XUV700", colour: "White", type: "FOUR_WHEELER" },
      pass: { id: "SLR-PRK-2026-018", validFrom: "2026-11-15", validTo: "2027-11-15" },
      presence: "INSIDE",
      documents: [{ kind: "RC", validTo: "2029-06-02", daysRemaining: 900, status: "VALID" }],
      checkedAt: "2026-12-15T00:00:00Z",
      source: "api",
    };
    const { container } = render(<VehicleRecord record={rec} detailLevel="full" />);
    const text = container.textContent ?? "";
    expect(text).toContain("ALLOWED");
    expect(text).toContain("All documents are valid");
    expect(text).toContain("Four-wheeler");
    expect(text).toContain("Inside the station");
    expect(text).toContain("Registration certificate (RC)");
    expect(text).toContain("2 Jun 2029");
    expect(text).toContain("Not available");
    expect(text).not.toContain("900d");
    expect(text).not.toContain("GREEN");
    expect(text).not.toContain("FOUR_WHEELER");
    expect(screen.getByText("Valid")).toBeInTheDocument();
  });
});
