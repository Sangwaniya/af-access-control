import { useEffect, useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { TimeInput } from "@astryxdesign/core/TimeInput";
import { ToggleButton } from "@astryxdesign/core/ToggleButton";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest } from "../api/client";
import {
  STATION_GATES,
  type ApproverStampRecord,
  type GateAccessWindowResponse,
  type OperatorMeResponse,
} from "../api/types";
import { humanGateLabel } from "../utils/humanLabels";
import {
  formatWeekdaysSummary,
  generateShiftCode,
  getAllAvailableLocalShifts,
  removeCustomShift,
  toIsoTimeString,
  upsertCustomShift,
  WEEKDAY_LABELS,
  type SavedShiftDefinition,
} from "../utils/shiftWindows";
import { BiometricApproverModal } from "./BiometricApproverModal";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { ClockIcon, PlusIcon, TrashIcon } from "./Icons";

interface ShiftManagerDialogProps {
  isOpen: boolean;
  onClose: () => void;
  me: OperatorMeResponse;
  token: string;
  serverWindows: GateAccessWindowResponse[];
  onShiftsUpdated: (savedShifts: SavedShiftDefinition[], syncedNewCode?: string) => void;
  onServerWindowsChanged?: () => Promise<void> | void;
}

export function ShiftManagerDialog({
  isOpen,
  onClose,
  me,
  token,
  serverWindows,
  onShiftsUpdated,
  onServerWindowsChanged,
}: ShiftManagerDialogProps) {
  const [shifts, setShifts] = useState<SavedShiftDefinition[]>(() =>
    getAllAvailableLocalShifts()
  );
  const [shiftName, setShiftName] = useState("");
  const [startTime, setStartTime] = useState("08:30");
  const [endTime, setEndTime] = useState("17:30");
  const [weekdays, setWeekdays] = useState<number[]>([0, 1, 2, 3, 4, 5]);
  const [gateIds, setGateIds] = useState<string[]>([...STATION_GATES]);

  const [pendingSyncShift, setPendingSyncShift] =
    useState<SavedShiftDefinition | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (isOpen) {
      setShifts(getAllAvailableLocalShifts());
      setStatusMsg(null);
      setErrorMsg(null);
    }
  }, [isOpen]);

  const syncedCodes = useMemo(
    () => new Set(serverWindows.map((w) => w.window_code)),
    [serverWindows]
  );

  const nextFreeTimezoneSlot = useMemo(() => {
    const used = new Set(serverWindows.map((w) => w.adms_timezone_id));
    for (let slot = 1; slot <= 50; slot++) {
      if (!used.has(slot)) return slot;
    }
    return null;
  }, [serverWindows]);

  function applyQuickTiming(name: string, start: string, end: string, days: number[]) {
    if (!shiftName.trim()) {
      setShiftName(name);
    }
    setStartTime(start);
    setEndTime(end);
    setWeekdays(days);
  }

  function handleSaveLocalShift() {
    setErrorMsg(null);
    setStatusMsg(null);

    const cleanName = shiftName.trim();
    if (cleanName.length < 2) {
      setErrorMsg("Enter a descriptive shift name (at least 2 characters).");
      return;
    }
    if (weekdays.length === 0) {
      setErrorMsg("Select at least one active weekday for this shift.");
      return;
    }
    if (gateIds.length === 0) {
      setErrorMsg("Select at least one station gate where this shift applies.");
      return;
    }

    const code = generateShiftCode(cleanName);
    upsertCustomShift({
      code,
      displayName: cleanName,
      startTime,
      endTime,
      weekdays: [...weekdays].sort((a, b) => a - b),
      allowedGateIds: [...gateIds],
      isBuiltInPreset: false,
    });

    const refreshed = getAllAvailableLocalShifts();
    setShifts(refreshed);
    onShiftsUpdated(refreshed, code);
    setShiftName("");
    setStatusMsg(
      `Saved custom shift "${cleanName}" (${startTime}–${endTime} IST) locally for reuse.`
    );
  }

  function handleDeleteCustomShift(code: string) {
    removeCustomShift(code);
    const refreshed = getAllAvailableLocalShifts();
    setShifts(refreshed);
    onShiftsUpdated(refreshed);
    setStatusMsg(`Removed saved custom shift ${code}.`);
  }

  async function handleConfirmHardwareSync(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (!pendingSyncShift) return;
    if (nextFreeTimezoneSlot === null) {
      setPendingSyncShift(null);
      setErrorMsg(
        "All 50 eSSL ZAM70 hardware timezone slots are currently assigned."
      );
      return;
    }
    setErrorMsg(null);
    setStatusMsg(null);

    try {
      const created = await apiRequest<GateAccessWindowResponse>(
        "/api/v1/access-windows",
        {
          method: "POST",
          token,
          approverTicket: ticket,
          body: {
            window_code: pendingSyncShift.code,
            adms_timezone_id: nextFreeTimezoneSlot,
            display_name: pendingSyncShift.displayName,
            start_time_ist: `${pendingSyncShift.startTime}:00`,
            end_time_ist: `${pendingSyncShift.endTime}:00`,
            allowed_weekdays: pendingSyncShift.weekdays,
            allowed_gate_ids: pendingSyncShift.allowedGateIds,
          },
        }
      );
      setPendingSyncShift(null);
      setStatusMsg(
        `Synced "${created.display_name}" to eSSL hardware Timezone Slot #${created.adms_timezone_id}.`
      );
      await onServerWindowsChanged?.();
    } catch (err) {
      setPendingSyncShift(null);
      setErrorMsg(
        formatOperatorError(err, "Failed to sync shift window to 38-FRT hardware")
      );
    }
  }

  return (
    <>
      <Dialog
        isOpen={isOpen}
        onOpenChange={(open) => {
          if (!open) onClose();
        }}
        aria-label="Manage Shift Time Windows"
        width={720}
      >
        <Layout
          header={
            <DialogHeader
              hasDivider
              title="Custom Shift Timings & Station Library"
              subtitle="Create reusable local shift schedules or sync windows directly to eSSL 38-FRT reader clocks"
              onOpenChange={(open) => {
                if (!open) onClose();
              }}
            />
          }
          content={<LayoutContent>
            <VStack gap={4}>
              <FeedbackBanner
                statusMsg={statusMsg}
                errorMsg={errorMsg}
                onDismissStatus={() => setStatusMsg(null)}
                onDismissError={() => setErrorMsg(null)}
              />

              <Card padding={4}>
                <VStack gap={3}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <HStack gap={1.5} vAlign="center">
                      <ClockIcon width={16} height={16} />
                      <Heading level={4}>Create &amp; Save Custom Shift</Heading>
                    </HStack>
                    <HStack gap={1} wrap="wrap">
                      <Button
                        size="sm"
                        variant="ghost"
                        label="06:00–14:00"
                        onClick={() =>
                          applyQuickTiming(
                            "Early Morning Duty",
                            "06:00",
                            "14:00",
                            [0, 1, 2, 3, 4, 5, 6]
                          )
                        }
                      />
                      <Button
                        size="sm"
                        variant="ghost"
                        label="14:00–22:00"
                        onClick={() =>
                          applyQuickTiming(
                            "Swing Watch Duty",
                            "14:00",
                            "22:00",
                            [0, 1, 2, 3, 4, 5, 6]
                          )
                        }
                      />
                      <Button
                        size="sm"
                        variant="ghost"
                        label="09:00–18:00"
                        onClick={() =>
                          applyQuickTiming(
                            "Civilian Office Hours",
                            "09:00",
                            "18:00",
                            [0, 1, 2, 3, 4, 5]
                          )
                        }
                      />
                    </HStack>
                  </HStack>

                  <Grid columns={{ minWidth: 190, max: 3 }} gap={3}>
                    <TextInput
                      label="Shift Display Name"
                      value={shiftName}
                      onChange={setShiftName}
                      isRequired
                      placeholder="e.g., Hangar Tech Shift"
                    />
                    <TimeInput
                      label="Shift Start Time (IST)"
                      value={toIsoTimeString(startTime)}
                      onChange={(v) => v && setStartTime(v.slice(0, 5))}
                      hourFormat="24h"
                      presentation="native"
                      isRequired
                    />
                    <TimeInput
                      label="Shift End Time (IST)"
                      value={toIsoTimeString(endTime)}
                      onChange={(v) => v && setEndTime(v.slice(0, 5))}
                      hourFormat="24h"
                      presentation="native"
                      isRequired
                    />
                  </Grid>

                  <VStack gap={1}>
                    <Text type="supporting" weight="semibold">
                      Active Weekdays
                    </Text>
                    <HStack gap={1} wrap="wrap">
                      {WEEKDAY_LABELS.map((dayLabel, idx) => {
                        const pressed = weekdays.includes(idx);
                        return (
                          <ToggleButton
                            key={dayLabel}
                            label={dayLabel}
                            size="sm"
                            isPressed={pressed}
                            onPressedChange={(next) =>
                              setWeekdays((prev) =>
                                next
                                  ? [...new Set([...prev, idx])].sort((a, b) => a - b)
                                  : prev.filter((d) => d !== idx)
                              )
                            }
                          />
                        );
                      })}
                    </HStack>
                  </VStack>

                  <VStack gap={1}>
                    <HStack hAlign="between" vAlign="center">
                      <Text type="supporting" weight="semibold">
                        Permitted Gate Corridors
                      </Text>
                      <Button
                        size="sm"
                        variant="ghost"
                        label={
                          gateIds.length === STATION_GATES.length
                            ? "Select G1–G3 Only"
                            : "Select All Gates"
                        }
                        onClick={() =>
                          setGateIds((prev) =>
                            prev.length === STATION_GATES.length
                              ? ["G1_TRICHY", "G2_MAIN", "G3_KADAMPADI"]
                              : [...STATION_GATES]
                          )
                        }
                      />
                    </HStack>
                    <Grid columns={{ minWidth: 185, max: 3 }} gap={1.5}>
                      {STATION_GATES.map((gid) => (
                        <CheckboxInput
                          key={gid}
                          label={humanGateLabel(gid)}
                          value={gateIds.includes(gid)}
                          onChange={(chk) =>
                            setGateIds((prev) =>
                              chk
                                ? [...new Set([...prev, gid])]
                                : prev.filter((item) => item !== gid)
                            )
                          }
                        />
                      ))}
                    </Grid>
                  </VStack>

                  <Banner
                    status="info"
                    collapsible={false}
                    title={`Shift Schedule Preview · ${startTime}–${endTime} IST`}
                    description={`${shiftName.trim() || "Custom Shift"} · ${formatWeekdaysSummary(
                      weekdays
                    )} · ${gateIds.length} gate corridor(s)`}
                  />

                  <HStack hAlign="end">
                    <Button
                      variant="primary"
                      icon={<PlusIcon width={14} height={14} />}
                      label="Save Custom Shift Locally"
                      onClick={handleSaveLocalShift}
                    />
                  </HStack>
                </VStack>
              </Card>

              <Divider />

              <VStack gap={2}>
                <HStack hAlign="between" vAlign="center">
                  <Heading level={4}>
                    Saved Custom Shifts &amp; Station Presets
                  </Heading>
                  <Badge
                    label={`${shifts.length} available locally`}
                    variant="info"
                  />
                </HStack>

                <VStack gap={1.5}>
                  {shifts.map((s) => {
                    const isSynced = syncedCodes.has(s.code);
                    return (
                      <Card key={s.code} padding={3}>
                        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                          <VStack gap={0.5}>
                            <HStack gap={1.5} vAlign="center" wrap="wrap">
                              <Text weight="semibold">{s.displayName}</Text>
                              <Badge
                                label={`${s.startTime}–${s.endTime} IST`}
                                variant="blue"
                              />
                              <Badge
                                label={
                                  isSynced
                                    ? "Synced to FRT"
                                    : s.isBuiltInPreset
                                    ? "Station Preset"
                                    : "Saved Custom"
                                }
                                variant={
                                  isSynced
                                    ? "green"
                                    : s.isBuiltInPreset
                                    ? "neutral"
                                    : "purple"
                                }
                              />
                            </HStack>
                            <Text type="supporting" color="secondary">
                              {formatWeekdaysSummary(s.weekdays)} ·{" "}
                              {s.allowedGateIds.length === STATION_GATES.length
                                ? "All 8 Gates"
                                : s.allowedGateIds.map(humanGateLabel).join(", ")}
                            </Text>
                          </VStack>

                          <HStack gap={1.5}>
                            {me.role === "MASTER_ADMIN" && !isSynced && (
                              <Button
                                size="sm"
                                variant="secondary"
                                label="Sync to FRT Hardware"
                                isDisabled={nextFreeTimezoneSlot === null}
                                onClick={() => setPendingSyncShift(s)}
                              />
                            )}
                            {!s.isBuiltInPreset && (
                              <Button
                                size="sm"
                                variant="ghost"
                                icon={<TrashIcon width={14} height={14} />}
                                label="Delete"
                                onClick={() => handleDeleteCustomShift(s.code)}
                              />
                            )}
                          </HStack>
                        </HStack>
                      </Card>
                    );
                  })}
                </VStack>
              </VStack>
            </VStack>
          </LayoutContent>}
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="end" width="100%">
                <Button variant="primary" label="Done" onClick={onClose} />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      <BiometricApproverModal
        isOpen={pendingSyncShift !== null}
        actionLabel={
          pendingSyncShift
            ? `Register Hardware Shift Window "${pendingSyncShift.displayName}" (${pendingSyncShift.startTime}–${pendingSyncShift.endTime} IST)`
            : "Register Shift Window"
        }
        expectedAction="ACCESS_WINDOW_MUTATION"
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmHardwareSync}
        onCancel={() => setPendingSyncShift(null)}
      />
    </>
  );
}
