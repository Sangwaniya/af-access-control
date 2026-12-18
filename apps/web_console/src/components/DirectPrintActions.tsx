import { useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { HStack } from "@astryxdesign/core/HStack";
import { Selector } from "@astryxdesign/core/Selector";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { VStack } from "@astryxdesign/core/VStack";
import { useEdgeScannerPrinter } from "../hooks/useEdgeScannerPrinter";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { PrinterIcon } from "./Icons";

interface DirectPrintActionsProps {
  token: string;
  jobTitle: string;
  browserPrintLabel: string;
  onBrowserPrint?: () => void;
  renderPngBase64: () => Promise<string>;
  pageSize?: "A4" | "LETTER" | "CARD_CR80" | "AUTO";
}

export function DirectPrintActions({
  token,
  jobTitle,
  browserPrintLabel,
  onBrowserPrint = () => window.print(),
  renderPngBase64,
  pageSize = "A4",
}: DirectPrintActionsProps) {
  const { printers, hasReadyPrinter, printingToUsb, printToPrinter } =
    useEdgeScannerPrinter(token, true);
  const [selectedPrinter, setSelectedPrinter] = useState<string>("");
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (printers.length === 0) return;
    if (!selectedPrinter || !printers.some((p) => p.queue_name === selectedPrinter)) {
      const preferred = printers.find((p) => p.is_default) ?? printers[0];
      if (preferred) setSelectedPrinter(preferred.queue_name);
    }
  }, [printers, selectedPrinter]);

  async function handleDirectUsbPrint() {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const contentB64 = await renderPngBase64();
      const res = await printToPrinter({
        printer_name: selectedPrinter || null,
        job_title: jobTitle,
        mime_type: "image/png",
        content_b64: contentB64,
        copies: 1,
        page_size: pageSize,
      });
      setStatusMsg(res.detail);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Direct USB print failed"));
    }
  }

  return (
    <VStack gap={1.5}>
      <FeedbackBanner
        statusMsg={statusMsg}
        errorMsg={errorMsg}
        onDismissStatus={() => setStatusMsg(null)}
        onDismissError={() => setErrorMsg(null)}
      />
      <HStack gap={2} vAlign="center" wrap="wrap" hAlign="end">
        {hasReadyPrinter && (
          <HStack gap={1.5} vAlign="center" wrap="wrap">
            <StatusDot variant="success" label="USB Printer Ready" />
            {printers.length > 1 ? (
              <Selector
                size="sm"
                placement="above"
                label="USB Printer"
                isLabelHidden
                value={selectedPrinter || undefined}
                onChange={(v) => v && setSelectedPrinter(v)}
                options={printers.map((p) => ({
                  value: p.queue_name,
                  label: p.display_name,
                }))}
              />
            ) : (
              <Badge
                variant="green"
                label={printers[0]?.display_name ?? "USB Printer"}
              />
            )}
            <Button
              size="sm"
              variant="primary"
              icon={<PrinterIcon width={14} height={14} />}
              label={printingToUsb ? "Sending to Printer..." : "Print via USB Printer"}
              isLoading={printingToUsb}
              isDisabled={printingToUsb}
              onClick={() => void handleDirectUsbPrint()}
            />
          </HStack>
        )}

        <Button
          size="sm"
          variant={hasReadyPrinter ? "secondary" : "primary"}
          icon={<PrinterIcon width={14} height={14} />}
          label={browserPrintLabel}
          onClick={onBrowserPrint}
        />
      </HStack>
    </VStack>
  );
}
