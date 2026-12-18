import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { HStack } from "@astryxdesign/core/HStack";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import type { EdgeScannerDeviceItem } from "../api/types";
import { CameraIcon, RefreshIcon, ScannerIcon } from "./Icons";

export type CaptureSourceMode = "CAMERA" | "PRINTER";

interface ScanSourceSelectorProps {
  sourceMode: CaptureSourceMode;
  onChangeSourceMode: (mode: CaptureSourceMode) => void;
  scanners: EdgeScannerDeviceItem[];
  hasReadyScanner: boolean;
  edgeConnected: boolean;
  selectedScannerId: string;
  onChangeScannerId: (deviceId: string) => void;
  checkingHardware: boolean;
  onRefreshHardware: () => void;
  scanningFromPrinter: boolean;
  onTriggerPrinterScan: () => void;
  printerActionLabel?: string;
  outputFormat?: "JPEG" | "PDF";
  onChangeOutputFormat?: (fmt: "JPEG" | "PDF") => void;
  dpi?: 150 | 200 | 300;
  onChangeDpi?: (dpi: 150 | 200 | 300) => void;
  showCameraOption?: boolean;
}

export function ScanSourceSelector({
  sourceMode,
  onChangeSourceMode,
  scanners,
  hasReadyScanner,
  edgeConnected,
  selectedScannerId,
  onChangeScannerId,
  checkingHardware,
  onRefreshHardware,
  scanningFromPrinter,
  onTriggerPrinterScan,
  printerActionLabel = "Scan from USB Printer",
  outputFormat,
  onChangeOutputFormat,
  dpi,
  onChangeDpi,
  showCameraOption = true,
}: ScanSourceSelectorProps) {
  const activeScanner =
    scanners.find((s) => s.device_id === selectedScannerId) ?? scanners[0] ?? null;

  return (
    <Card padding={2} variant={hasReadyScanner ? "blue" : "muted"}>
      <VStack gap={2}>
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
          <HStack gap={1.5} vAlign="center" wrap="wrap">
            <StatusDot
              variant={hasReadyScanner ? "success" : "neutral"}
              isPulsing={scanningFromPrinter}
              label={hasReadyScanner ? "USB Scanner Ready" : "USB Scanner Standby"}
            />
            <Text size="sm" weight="semibold">
              {hasReadyScanner && activeScanner
                ? `Connected USB Printer / Scanner: ${activeScanner.display_name}`
                : edgeConnected
                  ? "USB Printer / Scanner Not Detected"
                  : "Workstation USB Scanner Standby"}
            </Text>
            {hasReadyScanner && activeScanner && (
              <Badge variant="green" label={activeScanner.backend} />
            )}
          </HStack>

          <HStack gap={1.5} vAlign="center" wrap="wrap">
            {showCameraOption && (
              <SegmentedControl
                label="Capture Source"
                size="sm"
                value={sourceMode}
                onChange={(val) => onChangeSourceMode(val as CaptureSourceMode)}
              >
                <SegmentedControlItem
                  value="CAMERA"
                  label="Camera"
                  icon={<CameraIcon width={14} height={14} />}
                />
                <SegmentedControlItem
                  value="PRINTER"
                  label="USB Printer"
                  icon={<ScannerIcon width={14} height={14} />}
                />
              </SegmentedControl>
            )}
            <Button
              size="sm"
              variant="ghost"
              icon={<RefreshIcon width={14} height={14} />}
              label="Refresh USB Devices"
              isIconOnly
              isLoading={checkingHardware}
              onClick={onRefreshHardware}
              tooltip="Re-scan workstation USB printers and scanners"
            />
          </HStack>
        </HStack>

        {(sourceMode === "PRINTER" || !showCameraOption) && (
          <HStack gap={2} vAlign="end" wrap="wrap" hAlign="between">
            <HStack gap={2} vAlign="end" wrap="wrap">
              {scanners.length > 1 && (
                <Selector
                  size="sm"
                  placement="below"
                  label="Scanner Device"
                  value={activeScanner?.device_id}
                  onChange={(v) => v && onChangeScannerId(v)}
                  options={scanners.map((s) => ({
                    value: s.device_id,
                    label: s.display_name,
                  }))}
                />
              )}
              {outputFormat && onChangeOutputFormat && (
                <Selector
                  size="sm"
                  placement="below"
                  label="Format"
                  value={outputFormat}
                  onChange={(v) =>
                    v && onChangeOutputFormat(v as "JPEG" | "PDF")
                  }
                  options={[
                    { value: "JPEG", label: "JPEG Image" },
                    { value: "PDF", label: "PDF Document" },
                  ]}
                />
              )}
              {dpi && onChangeDpi && (
                <Selector
                  size="sm"
                  placement="below"
                  label="Resolution"
                  value={String(dpi)}
                  onChange={(v) =>
                    v && onChangeDpi(Number(v) as 150 | 200 | 300)
                  }
                  options={[
                    { value: "150", label: "150 DPI (Fast)" },
                    { value: "200", label: "200 DPI (Standard)" },
                    { value: "300", label: "300 DPI (Crisp OCR)" },
                  ]}
                />
              )}
            </HStack>

            <Button
              size="sm"
              variant="primary"
              icon={<ScannerIcon width={14} height={14} />}
              label={scanningFromPrinter ? "Scanning Page..." : printerActionLabel}
              isLoading={scanningFromPrinter}
              isDisabled={!hasReadyScanner || scanningFromPrinter}
              onClick={onTriggerPrinterScan}
            />
          </HStack>
        )}

        {(sourceMode === "PRINTER" || !showCameraOption) && !hasReadyScanner && (
          <Text size="sm" color="secondary">
            {edgeConnected
              ? "Plug in the HP USB printer/scanner and click Refresh USB Devices (Ubuntu requires sane-utils, sane-airscan & ipp-usb)."
              : "Direct USB scanning requires the workstation Edge Agent gateway (or use Camera / File Upload)."}
          </Text>
        )}
      </VStack>
    </Card>
  );
}
