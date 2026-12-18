import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConsoleProviders } from "../components/ConsoleProviders";
import { DirectPrintActions } from "../components/DirectPrintActions";
import { OfflineQrFetchDialog } from "../components/OfflineQrFetchDialog";
import { SupportingDocsPanel } from "../components/SupportingDocsPanel";
import { WebcamPhotoCaptureDialog } from "../components/WebcamPhotoCaptureDialog";

function makeCapabilitiesResponse() {
  return new Response(
    JSON.stringify({
      workstation_code: "WKS-PASS-01",
      assigned_gate_id: "PASS_SECTION",
      operating_mode: "ONLINE_SYNCED",
      qr_reader_enabled: true,
      qr_serial_device_path: null,
      adb_ba_enabled: false,
      adb_ba_status: "DISABLED_ON_THIS_WORKSTATION",
      adb_device_serial: null,
      adb_device_model: null,
      anpr_enabled: false,
      anpr_cameras: [],
      document_scanner_enabled: true,
      document_scanner_status: "CONNECTED_READY",
      document_scanner_devices: [
        {
          device_id: "airscan:escl:HP_Smart_Tank_520",
          display_name: "HP Smart Tank 520_540 series",
          vendor: "HP",
          model: "Smart Tank 520_540 series",
          backend: "ESCL",
          is_ready: true,
        },
      ],
      printer_enabled: true,
      printer_status: "CONNECTED_READY",
      printer_devices: [
        {
          queue_name: "HP_Smart_Tank_520_540_series",
          display_name: "HP Smart Tank 520_540 series",
          port_or_uri: "ipp://localhost:60000/ipp/print",
          is_default: true,
          state: "IDLE",
        },
      ],
    }),
    { status: 200 }
  );
}

describe("USB Printer / Scanner & Direct Pass Printing Flows", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("scans a document from the connected USB HP printer in SupportingDocsPanel and uploads it encrypted", async () => {
    let uploadedPayload: Record<string, unknown> | null = null;
    const savedList: unknown[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();

      if (url.includes("/api/v1/edge/hardware/capabilities")) {
        return makeCapabilitiesResponse();
      }
      if (url.includes("/api/v1/edge/hardware/scanner/scan") && method === "POST") {
        return new Response(
          JSON.stringify({
            device_id: "airscan:escl:HP_Smart_Tank_520",
            device_name: "HP Smart Tank 520_540 series",
            mime_type: "image/jpeg",
            filename: "printer_scan_20261215.jpg",
            byte_size: 4096,
            dpi: 200,
            content_b64: btoa("fake-jpeg-bytes"),
            scanned_at: "2026-12-15T02:30:00Z",
          }),
          { status: 200 }
        );
      }
      if (url.endsWith("/api/v1/identities/id-1/documents") && method === "GET") {
        return new Response(JSON.stringify(savedList), { status: 200 });
      }
      if (url.endsWith("/api/v1/identities/id-1/documents") && method === "POST") {
        uploadedPayload = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        savedList.push({
          id: "doc-usb-1",
          identity_id: "id-1",
          doc_title: uploadedPayload.doc_title,
          doc_kind: uploadedPayload.doc_kind,
          original_filename: uploadedPayload.original_filename,
          mime_type: uploadedPayload.mime_type,
          byte_size: 4096,
          payload_sha256: "abc123",
          uploaded_by_service_no: "IAF-10001",
          uploaded_at: "2026-12-15T02:30:05Z",
        });
        return new Response(JSON.stringify(savedList[0]), { status: 201 });
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders mode="light">
        <SupportingDocsPanel token="op-jwt" identityId="id-1" canDelete />
      </ConsoleProviders>
    );

    const scanBtn = await screen.findByRole("button", {
      name: /Scan & Attach from USB Printer/i,
    });
    await waitFor(() => expect(scanBtn).not.toBeDisabled());
    fireEvent.click(scanBtn);

    await waitFor(() => {
      expect(uploadedPayload).not.toBeNull();
      expect(uploadedPayload?.original_filename).toBe("printer_scan_20261215.jpg");
      expect(screen.getByText(/Attached encrypted document/i)).toBeInTheDocument();
    });
  });

  it("scans an ID card on the USB HP printer inside OfflineQrFetchDialog and extracts QR details", async () => {
    const sampleUid = ["9988", "7766", "5544"].join("");
    const qrPayload = `<PrintLetterBarcodeData uid="${sampleUid}" name="Asha Nair" gender="F" yob="1994" vtc="Sulur" state="Tamil Nadu"/>`;
    const appliedSpy = vi.fn();

    // Stub Image, canvas context, and jsQR path via mock image + canvas decode
    const originalCreateElement = document.createElement.bind(document);
    vi.spyOn(document, "createElement").mockImplementation(((tagName: string) => {
      const el = originalCreateElement(tagName);
      if (tagName.toLowerCase() === "canvas") {
        const canvas = el as HTMLCanvasElement;
        vi.spyOn(canvas, "getContext").mockReturnValue({
          drawImage: vi.fn(),
          getImageData: vi.fn(() => ({
            data: new Uint8ClampedArray(16),
            width: 2,
            height: 2,
          })),
        } as unknown as CanvasRenderingContext2D);
      }
      return el;
    }) as typeof document.createElement);

    // Mock Image onload immediately for data URLs
    const OriginalImage = globalThis.Image;
    class MockImage {
      width = 400;
      height = 300;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      set src(_val: string) {
        setTimeout(() => this.onload?.(), 0);
      }
    }
    vi.stubGlobal("Image", MockImage);

    // Mock jsqr module dynamically via spy on offlineCardScanner
    const scannerMod = await import("../utils/offlineCardScanner");
    vi.spyOn(scannerMod, "decodeQrFromCanvas").mockReturnValue(qrPayload);

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/edge/hardware/capabilities")) {
        return makeCapabilitiesResponse();
      }
      if (url.includes("/api/v1/edge/hardware/scanner/scan") && method === "POST") {
        return new Response(
          JSON.stringify({
            device_id: "airscan:escl:HP_Smart_Tank_520",
            device_name: "HP Smart Tank 520_540 series",
            mime_type: "image/jpeg",
            filename: "card_scan.jpg",
            byte_size: 2048,
            dpi: 200,
            content_b64: btoa("fake-card-jpeg"),
            scanned_at: "2026-12-15T02:35:00Z",
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/edge/hardware/qr/decode") && method === "POST") {
        return new Response(
          JSON.stringify({
            qr_kind: "VISITOR_AADHAAR",
            demographics: {
              full_name: "Asha Nair",
              year_of_birth: 1994,
              gender: "F",
              locality_city_state: "Sulur, Tamil Nadu",
              embedded_photo_b64: null,
              id_redaction_marker: "[Aadhaar Redacted]",
              verified_offline_qr: true,
            },
            sticky_slip_verified: false,
            sticky_slip_identity_id: null,
            sticky_slip_device_pin: null,
            sticky_slip_display_pass_code: null,
            sticky_slip_version: null,
            signature_verified: null,
            signature_algo: null,
            id_redaction_marker: "[Aadhaar Redacted]",
            decoded_at: "2026-12-15T02:35:01Z",
          }),
          { status: 200 }
        );
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    try {
      render(
        <ConsoleProviders mode="light">
          <OfflineQrFetchDialog
            isOpen
            token="op-jwt"
            onClose={() => {}}
            onApplyDetails={appliedSpy}
          />
        </ConsoleProviders>
      );

      // Switch to USB Printer source
      const printerRadio = await screen.findByRole("radio", { name: /USB Printer/i });
      fireEvent.click(printerRadio);

      const scanCardBtn = await screen.findByRole("button", {
        name: /Scan Card & Extract Details/i,
      });
      await waitFor(() => expect(scanCardBtn).not.toBeDisabled());
      fireEvent.click(scanCardBtn);

      await waitFor(() => {
        expect(screen.getByText("Asha Nair")).toBeInTheDocument();
        expect(screen.getByText("Sulur, Tamil Nadu")).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole("button", { name: /Use Details \/ Insert/i }));
      expect(appliedSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          fullName: "Asha Nair",
          permanentAddress: "Sulur, Tamil Nadu",
          redactionMarker: "[Aadhaar Redacted]",
        })
      );
    } finally {
      vi.stubGlobal("Image", OriginalImage);
    }
  });

  it("scans visitor photo from USB printer in WebcamPhotoCaptureDialog and prints pass via DirectPrintActions", async () => {
    const captureSpy = vi.fn();
    let printReqBody: Record<string, unknown> | null = null;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/edge/hardware/capabilities")) {
        return makeCapabilitiesResponse();
      }
      if (url.includes("/api/v1/edge/hardware/scanner/scan") && method === "POST") {
        return new Response(
          JSON.stringify({
            device_id: "airscan:escl:HP_Smart_Tank_520",
            device_name: "HP Smart Tank 520_540 series",
            mime_type: "image/jpeg",
            filename: "photo_scan.jpg",
            byte_size: 1024,
            dpi: 200,
            content_b64: btoa("scanned-photo-b64"),
            scanned_at: "2026-12-15T02:40:00Z",
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/edge/hardware/printer/print") && method === "POST") {
        printReqBody = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return new Response(
          JSON.stringify({
            printer_name: "HP_Smart_Tank_520_540_series",
            job_id: "HP_Smart_Tank_520_540_series-77",
            job_title: String(printReqBody.job_title ?? "Pass"),
            copies: 1,
            printed_at: "2026-12-15T02:41:00Z",
            detail: "Sent 1 copy/copies to HP_Smart_Tank_520_540_series (Job HP_Smart_Tank_520_540_series-77)",
          }),
          { status: 200 }
        );
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders mode="light">
        <>
          <WebcamPhotoCaptureDialog
            isOpen
            token="op-jwt"
            onClose={() => {}}
            onCapturePhoto={captureSpy}
          />
          <DirectPrintActions
            token="op-jwt"
            jobTitle="Pass-SUL-99"
            browserPrintLabel="Print Visitor Pass"
            renderPngBase64={async () => btoa("fake-png-pass")}
          />
        </>
      </ConsoleProviders>
    );

    const printerRadio = await screen.findByRole("radio", { name: /USB Printer/i });
    fireEvent.click(printerRadio);

    const scanPhotoBtn = await screen.findByRole("button", {
      name: /Scan Photo from USB Printer/i,
    });
    await waitFor(() => expect(scanPhotoBtn).not.toBeDisabled());
    fireEvent.click(scanPhotoBtn);

    const useBtn = await screen.findByRole("button", { name: /Use Scanned Photo/i });
    await waitFor(() => expect(useBtn).not.toBeDisabled());
    fireEvent.click(useBtn);
    expect(captureSpy).toHaveBeenCalledWith(btoa("scanned-photo-b64"));

    const usbPrintBtn = await screen.findByRole("button", {
      name: /Print via USB Printer/i,
    });
    fireEvent.click(usbPrintBtn);

    await waitFor(() => {
      expect(printReqBody).not.toBeNull();
      expect(printReqBody?.printer_name).toBe("HP_Smart_Tank_520_540_series");
      expect(screen.getByText(/Job HP_Smart_Tank_520_540_series-77/i)).toBeInTheDocument();
    });
  });
});
