import { describe, expect, it, beforeAll, afterAll, afterEach } from "vitest";
import { setupServer } from "msw/node";
import { render, screen } from "@testing-library/react";
import { RegistryClient } from "../api/registryClient";
import { isValidIndianPlateFormat, adaptRegistryResponse } from "../api/registrySchema";
import { INITIAL_GATE_STATE, gateReducer } from "../state/gateMachine";
import { registryMockHandlers, setMockScenario, TN37_ALLOWED_PAYLOAD } from "../mocks/handlers";
import { App } from "../App";

const server = setupServer(...registryMockHandlers);

beforeAll(() => server.listen());
afterEach(() => {
  server.resetHandlers();
  setMockScenario("allowed");
});
afterAll(() => server.close());

describe("Registry API & Gate State Machine", () => {
  it("validates Indian standard and BH plates", () => {
    expect(isValidIndianPlateFormat("TN37DQ4318")).toBe(true);
    expect(isValidIndianPlateFormat("22BH6517AA")).toBe(true);
    expect(isValidIndianPlateFormat("BAD??")).toBe(false);
  });

  it("adapts TN37DQ4318 payload cleanly without raw enums", () => {
    const res = adaptRegistryResponse(TN37_ALLOWED_PAYLOAD, "2026-12-15T00:00:00Z");
    expect(res.verdict).toBe("ALLOWED");
    expect(res.vehicle?.type).toBe("Four-wheeler");
    expect(res.documents).toHaveLength(5);
  });

  it("never returns ALLOWED on 500, 401, 404, or invalid JSON", async () => {
    const client = new RegistryClient();
    setMockScenario("error_500");
    const r500 = await client.lookupPlate("TN37DQ4318", { baseUrl: "http://localhost/api/v1/vehicles", cacheTtlMs: 0 });
    expect(r500.verdict).toBe("ERROR");

    setMockScenario("auth_401");
    const r401 = await client.lookupPlate("TN37DQ4318", { baseUrl: "http://localhost/api/v1/vehicles", cacheTtlMs: 0 });
    expect(r401.verdict).toBe("ERROR");

    setMockScenario("invalid_json");
    const rBad = await client.lookupPlate("TN37DQ4318", { baseUrl: "http://localhost/api/v1/vehicles", cacheTtlMs: 0 });
    expect(rBad.verdict).toBe("ERROR");

    setMockScenario("unknown_404");
    const r404 = await client.lookupPlate("UNKNOWN404", { baseUrl: "http://localhost/api/v1/vehicles", cacheTtlMs: 0 });
    expect(r404.verdict).toBe("UNKNOWN");
  });

  it("handles queue, cooldown duplicates, and out-of-order requestIds", () => {
    let s = gateReducer(INITIAL_GATE_STATE, {
      type: "NEW_DETECTION",
      nowMs: 1000,
      detection: { plate: "TN37DQ4318", confidence: 0.99, cameraId: "c1", tsUtc: "t1" },
    });
    expect(s.phase).toBe("CHECKING");
    const req1 = s.requestId;

    // Duplicate within cooldown ignored
    s = gateReducer(s, {
      type: "NEW_DETECTION",
      nowMs: 2000,
      detection: { plate: "TN37DQ4318", confidence: 0.99, cameraId: "c1", tsUtc: "t2" },
    });
    expect(s.queue).toHaveLength(0);

    // Different vehicle queued while checking
    s = gateReducer(s, {
      type: "NEW_DETECTION",
      nowMs: 2500,
      detection: { plate: "MH12AB1234", confidence: 0.99, cameraId: "c1", tsUtc: "t3" },
    });
    expect(s.queue).toHaveLength(1);

    // Stale requestId ignored
    s = gateReducer(s, {
      type: "LOOKUP_COMPLETE",
      requestId: req1 - 1,
      result: { plate: "OLD", verdict: "ALLOWED", reasons: [], documents: [], checkedAt: "t", source: "api" },
    });
    expect(s.phase).toBe("CHECKING");
  });

  it("renders 5 top-level navigation items in the React shell", () => {
    render(<App />);
    expect(screen.getByRole("link", { name: "Gate" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "History" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Cameras" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Settings" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "System" })).toBeInTheDocument();
  });
});
