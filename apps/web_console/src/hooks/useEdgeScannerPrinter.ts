import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchEdgeHardwareCapabilities,
  fetchEdgePrinterStatus,
  fetchEdgeScannerStatus,
  printDocumentToEdge,
  scanDocumentFromEdge,
} from "../api/client";
import type {
  EdgeDocumentPrintRequest,
  EdgeDocumentPrintResponse,
  EdgeDocumentScanRequest,
  EdgeDocumentScanResponse,
  EdgeHardwareDeviceState,
  EdgePrinterDeviceItem,
  EdgeScannerDeviceItem,
} from "../api/types";

export interface UseEdgeScannerPrinterResult {
  edgeBaseUrl: string | null;
  edgeConnected: boolean;
  scannerEnabled: boolean;
  scannerStatus: EdgeHardwareDeviceState;
  scanners: EdgeScannerDeviceItem[];
  hasReadyScanner: boolean;
  printerEnabled: boolean;
  printerStatus: EdgeHardwareDeviceState;
  printers: EdgePrinterDeviceItem[];
  hasReadyPrinter: boolean;
  checkingHardware: boolean;
  scanningFromPrinter: boolean;
  printingToUsb: boolean;
  refreshHardware: (forceRefresh?: boolean) => Promise<void>;
  scanFromPrinter: (request?: EdgeDocumentScanRequest) => Promise<EdgeDocumentScanResponse>;
  printToPrinter: (request: EdgeDocumentPrintRequest) => Promise<EdgeDocumentPrintResponse>;
}

export function base64ToDataUrl(b64: string, mimeType: string): string {
  return `data:${mimeType};base64,${b64}`;
}

export function useEdgeScannerPrinter(
  token: string | null | undefined,
  active = true
): UseEdgeScannerPrinterResult {
  const [edgeBaseUrl, setEdgeBaseUrl] = useState<string | null>(null);
  const [scannerEnabled, setScannerEnabled] = useState(false);
  const [scannerStatus, setScannerStatus] = useState<EdgeHardwareDeviceState>(
    "DISABLED_ON_THIS_WORKSTATION"
  );
  const [scanners, setScanners] = useState<EdgeScannerDeviceItem[]>([]);
  const [printerEnabled, setPrinterEnabled] = useState(false);
  const [printerStatus, setPrinterStatus] = useState<EdgeHardwareDeviceState>(
    "DISABLED_ON_THIS_WORKSTATION"
  );
  const [printers, setPrinters] = useState<EdgePrinterDeviceItem[]>([]);
  const [checkingHardware, setCheckingHardware] = useState(false);
  const [scanningFromPrinter, setScanningFromPrinter] = useState(false);
  const [printingToUsb, setPrintingToUsb] = useState(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const refreshHardware = useCallback(
    async (forceRefresh = false) => {
      if (!active || !token) return;
      setCheckingHardware(true);
      try {
        const endpoint = await fetchEdgeHardwareCapabilities(token);
        if (!mountedRef.current) return;
        if (!endpoint) {
          setEdgeBaseUrl(null);
          setScannerEnabled(false);
          setScannerStatus("DISABLED_ON_THIS_WORKSTATION");
          setScanners([]);
          setPrinterEnabled(false);
          setPrinterStatus("DISABLED_ON_THIS_WORKSTATION");
          setPrinters([]);
          return;
        }
        setEdgeBaseUrl(endpoint.baseUrl);
        if (forceRefresh) {
          const [scanRes, printRes] = await Promise.all([
            fetchEdgeScannerStatus(endpoint.baseUrl, token, true).catch(() => null),
            fetchEdgePrinterStatus(endpoint.baseUrl, token, true).catch(() => null),
          ]);
          if (!mountedRef.current) return;
          if (scanRes) {
            setScannerEnabled(scanRes.enabled);
            setScannerStatus(scanRes.state);
            setScanners(scanRes.devices);
          }
          if (printRes) {
            setPrinterEnabled(printRes.enabled);
            setPrinterStatus(printRes.state);
            setPrinters(printRes.printers);
          }
          return;
        }
        const caps = endpoint.capabilities;
        setScannerEnabled(Boolean(caps.document_scanner_enabled));
        setScannerStatus(
          caps.document_scanner_status ?? "DISABLED_ON_THIS_WORKSTATION"
        );
        setScanners(
          Array.isArray(caps.document_scanner_devices)
            ? caps.document_scanner_devices
            : []
        );
        setPrinterEnabled(Boolean(caps.printer_enabled));
        setPrinterStatus(caps.printer_status ?? "DISABLED_ON_THIS_WORKSTATION");
        setPrinters(Array.isArray(caps.printer_devices) ? caps.printer_devices : []);
      } finally {
        if (mountedRef.current) {
          setCheckingHardware(false);
        }
      }
    },
    [active, token]
  );

  useEffect(() => {
    void refreshHardware(false);
  }, [refreshHardware]);

  const scanFromPrinter = useCallback(
    async (request: EdgeDocumentScanRequest = {}) => {
      if (edgeBaseUrl === null) {
        throw new Error(
          "Workstation Edge Agent is unavailable on this browser origin. Open via the local workstation Edge gateway."
        );
      }
      setScanningFromPrinter(true);
      try {
        return await scanDocumentFromEdge(edgeBaseUrl, request, token ?? null);
      } finally {
        if (mountedRef.current) {
          setScanningFromPrinter(false);
        }
      }
    },
    [edgeBaseUrl, token]
  );

  const printToPrinter = useCallback(
    async (request: EdgeDocumentPrintRequest) => {
      if (edgeBaseUrl === null) {
        throw new Error(
          "Workstation Edge Agent is unavailable on this browser origin. Use Browser Print or open via workstation gateway."
        );
      }
      setPrintingToUsb(true);
      try {
        return await printDocumentToEdge(edgeBaseUrl, request, token ?? null);
      } finally {
        if (mountedRef.current) {
          setPrintingToUsb(false);
        }
      }
    },
    [edgeBaseUrl, token]
  );

  return {
    edgeBaseUrl,
    edgeConnected: edgeBaseUrl !== null,
    scannerEnabled,
    scannerStatus,
    scanners,
    hasReadyScanner:
      scannerEnabled &&
      scannerStatus === "CONNECTED_READY" &&
      scanners.length > 0,
    printerEnabled,
    printerStatus,
    printers,
    hasReadyPrinter:
      printerEnabled &&
      printerStatus === "CONNECTED_READY" &&
      printers.length > 0,
    checkingHardware,
    scanningFromPrinter,
    printingToUsb,
    refreshHardware,
    scanFromPrinter,
    printToPrinter,
  };
}
