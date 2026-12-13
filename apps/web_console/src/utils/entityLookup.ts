import { apiRequest } from "../api/client";
import type {
  EdgeHardwareDeviceState,
  IdentityDetailResponse,
  VehicleDetailResponse,
  VisitorPassResponse,
} from "../api/types";
import type { InspectedEntity } from "../components/EntityInspectorDrawer";

export function adbBadgeMeta(
  state: EdgeHardwareDeviceState,
  serial: string | null
): { label: string; variant: "green" | "yellow" | "red" | "neutral" } {
  switch (state) {
    case "CONNECTED_READY":
      return {
        label: `ADB BA Connected: ${serial ?? "USB Ready"}`,
        variant: "green",
      };
    case "DEVICE_UNAUTHORIZED":
      return {
        label: `ADB Unauthorized (${serial ?? "Check USB Prompt"})`,
        variant: "yellow",
      };
    case "DISCONNECTED":
      return {
        label: "ADB Disconnected · Check USB",
        variant: "red",
      };
    case "DISABLED_ON_THIS_WORKSTATION":
      return {
        label: "ADB BA Disabled on PC",
        variant: "neutral",
      };
  }
}

export async function fetchInspectedEntity(
  token: string,
  kind: "IDENTITY" | "VEHICLE" | "VISITOR_PASS",
  entityId: string
): Promise<InspectedEntity> {
  if (kind === "IDENTITY") {
    const data = await apiRequest<IdentityDetailResponse>(
      `/api/v1/identities/${encodeURIComponent(entityId)}`,
      { token }
    );
    return { kind: "IDENTITY", data };
  }
  if (kind === "VEHICLE") {
    const data = await apiRequest<VehicleDetailResponse>(
      `/api/v1/vehicles/${encodeURIComponent(entityId)}`,
      { token }
    );
    return { kind: "VEHICLE", data };
  }
  const data = await apiRequest<VisitorPassResponse>(
    `/api/v1/visitors/passes/${encodeURIComponent(entityId)}`,
    { token }
  );
  return { kind: "VISITOR_PASS", data };
}
