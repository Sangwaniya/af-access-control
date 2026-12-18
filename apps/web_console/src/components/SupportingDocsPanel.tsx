import { useCallback, useEffect, useRef, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { FileInput } from "@astryxdesign/core/FileInput";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Selector } from "@astryxdesign/core/Selector";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest } from "../api/client";
import type {
  IdentityDocumentSummaryResponse,
  IdentityDocumentUploadRequest,
} from "../api/types";
import {
  base64ToDataUrl,
  useEdgeScannerPrinter,
} from "../hooks/useEdgeScannerPrinter";
import { DocumentPreviewModal } from "./DocumentPreviewModal";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { type CaptureSourceMode, ScanSourceSelector } from "./ScanSourceSelector";

export interface StagedSupportingDocument {
  localId: string;
  doc_title: string;
  doc_kind: string;
  original_filename: string;
  mime_type: string;
  content_b64: string;
  dataUrl: string;
  byteSize: number;
}

const DOC_KIND_OPTIONS = [
  { label: "Joining / Posting Order", value: "JOINING_ORDER" },
  { label: "Sponsor Authorization Letter", value: "SPONSOR_LETTER" },
  { label: "Police Verification (PV) Form", value: "POLICE_VERIFICATION" },
  { label: "Service / Dependents ID Copy", value: "ID_VERIFICATION_COPY" },
  { label: "School Admission / Bonafide", value: "SCHOOL_BONAFIDE" },
  { label: "Other Supporting Scan", value: "SUPPORTING_DOC" },
];

const ACCEPTED_MIME_TYPES = new Set([
  "application/pdf",
  "image/png",
  "image/jpeg",
  "image/webp",
]);

function readFileAsBase64(file: File): Promise<{ b64: string; dataUrl: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result ?? "");
      const idx = result.indexOf(",");
      resolve({
        b64: idx >= 0 ? result.slice(idx + 1) : result,
        dataUrl: result,
      });
    };
    reader.onerror = () => reject(new Error(`Unable to read file ${file.name}`));
    reader.readAsDataURL(file);
  });
}

interface SupportingDocsPanelProps {
  token: string;
  identityId?: string | null;
  stagedDocs?: StagedSupportingDocument[];
  onStagedDocsChange?: (docs: StagedSupportingDocument[]) => void;
  canDelete?: boolean;
}

export function SupportingDocsPanel({
  token,
  identityId = null,
  stagedDocs = [],
  onStagedDocsChange,
  canDelete = false,
}: SupportingDocsPanelProps) {
  const [savedDocs, setSavedDocs] = useState<IdentityDocumentSummaryResponse[]>([]);
  const [docKind, setDocKind] = useState("SPONSOR_LETTER");
  const [docTitle, setDocTitle] = useState("");
  const [selectedFile, setSelectedFile] = useState<File | File[] | null>(null);
  const [cameraOpen, setCameraOpen] = useState(false);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [previewDoc, setPreviewDoc] = useState<IdentityDocumentSummaryResponse | null>(null);
  const [previewStaged, setPreviewStaged] = useState<StagedSupportingDocument | null>(null);
  const [sourceMode, setSourceMode] = useState<CaptureSourceMode>("CAMERA");
  const [selectedScannerId, setSelectedScannerId] = useState("");
  const [scanOutputFormat, setScanOutputFormat] = useState<"JPEG" | "PDF">("JPEG");
  const [scanDpi, setScanDpi] = useState<150 | 200 | 300>(200);
  const userPickedSourceRef = useRef(false);

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const {
    edgeConnected,
    scanners,
    hasReadyScanner,
    checkingHardware,
    scanningFromPrinter,
    refreshHardware,
    scanFromPrinter,
  } = useEdgeScannerPrinter(token, true);

  useEffect(() => {
    if (scanners.length > 0 && !selectedScannerId) {
      setSelectedScannerId(scanners[0]?.device_id ?? "");
    }
  }, [scanners, selectedScannerId]);

  useEffect(() => {
    if (hasReadyScanner && !userPickedSourceRef.current && !cameraOpen) {
      setSourceMode("PRINTER");
    }
  }, [hasReadyScanner, cameraOpen]);

  const loadDocuments = useCallback(async () => {
    if (!identityId) return;
    try {
      const list = await apiRequest<IdentityDocumentSummaryResponse[]>(
        `/api/v1/identities/${identityId}/documents`,
        { token }
      );
      setSavedDocs(Array.isArray(list) ? list : []);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to fetch attached supporting documents"));
    }
  }, [identityId, token]);

  useEffect(() => {
    void loadDocuments();
  }, [loadDocuments]);

  useEffect(() => {
    return () => {
      streamRef.current?.getTracks().forEach((t) => t.stop());
    };
  }, []);

  async function attachPayload(payload: {
    title: string;
    kind: string;
    filename: string;
    mimeType: string;
    b64: string;
    dataUrl: string;
    byteSize: number;
  }) {
    setErrorMsg(null);
    setStatusMsg(null);
    if (identityId) {
      setBusy(true);
      try {
        const reqBody: IdentityDocumentUploadRequest = {
          doc_title: payload.title,
          doc_kind: payload.kind,
          original_filename: payload.filename,
          mime_type: payload.mimeType,
          content_b64: payload.b64,
        };
        await apiRequest<IdentityDocumentSummaryResponse>(
          `/api/v1/identities/${identityId}/documents`,
          { method: "POST", token, body: reqBody }
        );
        setDocTitle("");
        setSelectedFile(null);
        setStatusMsg(`Attached encrypted document "${payload.title}"`);
        await loadDocuments();
      } catch (err) {
        setErrorMsg(formatOperatorError(err, "Failed to upload supporting document"));
      } finally {
        setBusy(false);
      }
      return;
    }

    if (onStagedDocsChange) {
      const item: StagedSupportingDocument = {
        localId: `staged-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        doc_title: payload.title,
        doc_kind: payload.kind,
        original_filename: payload.filename,
        mime_type: payload.mimeType,
        content_b64: payload.b64,
        dataUrl: payload.dataUrl,
        byteSize: payload.byteSize,
      };
      onStagedDocsChange([...stagedDocs, item]);
      setDocTitle("");
      setSelectedFile(null);
      setStatusMsg(`Staged "${payload.title}" — will upload encrypted upon Save Pass`);
    }
  }

  async function handleFileSelect(val: File | File[] | null) {
    setSelectedFile(val);
    const file = Array.isArray(val) ? val[0] : val;
    if (!file) return;
    if (!ACCEPTED_MIME_TYPES.has(file.type)) {
      setErrorMsg("Supported formats: PDF, PNG, JPG, or WEBP (max 5 MB).");
      return;
    }
    if (file.size > 5_242_880) {
      setErrorMsg("File exceeds 5 MB per supporting scan limit.");
      return;
    }
    const { b64, dataUrl } = await readFileAsBase64(file);
    const resolvedTitle =
      docTitle.trim() || file.name.replace(/\.[^.]+$/, "") || "Supporting Scan";
    await attachPayload({
      title: resolvedTitle,
      kind: docKind,
      filename: file.name,
      mimeType: file.type,
      b64,
      dataUrl,
      byteSize: file.size,
    });
  }

  async function handleOpenCameraScanner() {
    setCameraError(null);
    if (!navigator.mediaDevices?.getUserMedia) {
      setCameraError(
        "Direct USB scanner/camera API unavailable in this browser context. Use File Upload below."
      );
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: true });
      streamRef.current = stream;
      setCameraOpen(true);
      setTimeout(() => {
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
          void videoRef.current.play();
        }
      }, 60);
    } catch {
      setCameraError("Camera/scanner permission denied or device busy. Use file picker below.");
    }
  }

  function handleStopCamera() {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    setCameraOpen(false);
  }

  async function handleCaptureScanFrame() {
    const video = videoRef.current;
    if (!video) return;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth || 1024;
    canvas.height = video.videoHeight || 768;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    const dataUrl = canvas.toDataURL("image/jpeg", 0.88);
    const b64 = dataUrl.split(",", 2)[1] ?? "";
    const byteSize = Math.ceil((b64.length * 3) / 4);
    const title = docTitle.trim() || `Scanned ${docKind.replace(/_/g, " ")}`;
    await attachPayload({
      title,
      kind: docKind,
      filename: `scan_${Date.now()}.jpg`,
      mimeType: "image/jpeg",
      b64,
      dataUrl,
      byteSize,
    });
    handleStopCamera();
  }

  async function handlePrinterScanAttach() {
    setErrorMsg(null);
    setCameraError(null);
    setStatusMsg(null);
    try {
      const scan = await scanFromPrinter({
        device_id: selectedScannerId || null,
        dpi: scanDpi,
        color_mode: "COLOR",
        output_format: scanOutputFormat,
      });
      const title =
        docTitle.trim() ||
        `Scanned ${docKind.replace(/_/g, " ")} (${scan.device_name})`;
      await attachPayload({
        title,
        kind: docKind,
        filename: scan.filename,
        mimeType: scan.mime_type,
        b64: scan.content_b64,
        dataUrl: base64ToDataUrl(scan.content_b64, scan.mime_type),
        byteSize: scan.byte_size,
      });
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to scan document from USB printer"));
    }
  }

  async function handleDeleteSaved(docId: string) {
    if (!identityId) return;
    try {
      await apiRequest(`/api/v1/identities/${identityId}/documents/${docId}`, {
        method: "DELETE",
        token,
      });
      await loadDocuments();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to delete supporting document"));
    }
  }

  return (
    <Card padding={3}>
      <VStack gap={3}>
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
          <Heading level={5}>
            Supporting Verification Documents (Scan / Attach &amp; Click to View)
          </Heading>
          <Badge
            variant={savedDocs.length + stagedDocs.length > 0 ? "green" : "neutral"}
            label={`${savedDocs.length + stagedDocs.length} Attached`}
          />
        </HStack>

        <FeedbackBanner statusMsg={statusMsg} errorMsg={errorMsg ?? cameraError} />

        <ScanSourceSelector
          sourceMode={sourceMode}
          onChangeSourceMode={(mode) => {
            userPickedSourceRef.current = true;
            setSourceMode(mode);
            if (mode === "PRINTER" && cameraOpen) {
              handleStopCamera();
            }
          }}
          scanners={scanners}
          hasReadyScanner={hasReadyScanner}
          edgeConnected={edgeConnected}
          selectedScannerId={selectedScannerId}
          onChangeScannerId={setSelectedScannerId}
          checkingHardware={checkingHardware}
          onRefreshHardware={() => void refreshHardware(true)}
          scanningFromPrinter={scanningFromPrinter}
          onTriggerPrinterScan={() => void handlePrinterScanAttach()}
          printerActionLabel="Scan & Attach from USB Printer"
          outputFormat={scanOutputFormat}
          onChangeOutputFormat={setScanOutputFormat}
          dpi={scanDpi}
          onChangeDpi={setScanDpi}
        />

        <HStack gap={2} wrap="wrap" vAlign="end">
          <Selector
            placement="below"
            label="Document Category"
            value={docKind}
            onChange={setDocKind}
            options={DOC_KIND_OPTIONS}
            size="sm"
          />
          <TextInput
            label="Document Title / Label"
            value={docTitle}
            onChange={setDocTitle}
            placeholder="e.g., Sponsor Posting Order"
            size="sm"
          />
          {sourceMode === "CAMERA" && (
            <Button
              size="sm"
              variant="secondary"
              label={cameraOpen ? "Close Scanner Camera" : "Scan via Camera"}
              onClick={() =>
                cameraOpen ? handleStopCamera() : void handleOpenCameraScanner()
              }
            />
          )}
        </HStack>

        {cameraOpen && (
          <VStack gap={2}>
            <video
              ref={videoRef}
              autoPlay
              playsInline
              muted
              style={{
                width: "100%",
                maxHeight: 240,
                borderRadius: "8px",
                background: "#000000",
                border: "1px solid var(--color-border, #334155)",
              }}
            />
            <HStack gap={2}>
              <Button
                size="sm"
                variant="primary"
                label="Capture Scan Image"
                onClick={() => void handleCaptureScanFrame()}
              />
              <Button
                size="sm"
                variant="ghost"
                label="Cancel"
                onClick={handleStopCamera}
              />
            </HStack>
          </VStack>
        )}

        <FileInput
          label="Attach Scanned PDF or Image (JPG / PNG)"
          accept=".pdf,.png,.jpg,.jpeg,.webp,application/pdf,image/png,image/jpeg,image/webp"
          value={selectedFile}
          onChange={(f) => void handleFileSelect(f)}
          isLoading={busy}
          maxSize={5_242_880}
          placeholder="Select scan or PDF up to 5 MB"
        />

        {(savedDocs.length > 0 || stagedDocs.length > 0) && (
          <VStack gap={1.5}>
            <Text type="supporting" weight="semibold">
              Click any document to inspect offline:
            </Text>
            <HStack gap={2} wrap="wrap">
              {savedDocs.map((doc) => (
                <HStack key={doc.id} gap={1} vAlign="center">
                  <button
                    type="button"
                    className="afs-doc-thumb-chip"
                    onClick={() => {
                      setPreviewStaged(null);
                      setPreviewDoc(doc);
                    }}
                  >
                    <span>{doc.doc_title}</span>
                    <Badge
                      variant="blue"
                      label={`${(doc.byte_size / 1024).toFixed(0)}KB`}
                    />
                  </button>
                  {canDelete && (
                    <Button
                      size="sm"
                      variant="ghost"
                      label="×"
                      onClick={() => void handleDeleteSaved(doc.id)}
                    />
                  )}
                </HStack>
              ))}
              {stagedDocs.map((s) => (
                <HStack key={s.localId} gap={1} vAlign="center">
                  <button
                    type="button"
                    className="afs-doc-thumb-chip"
                    onClick={() => {
                      setPreviewDoc(null);
                      setPreviewStaged(s);
                    }}
                  >
                    <span>{s.doc_title}</span>
                    <Badge variant="yellow" label="Staged" />
                  </button>
                  {onStagedDocsChange && (
                    <Button
                      size="sm"
                      variant="ghost"
                      label="×"
                      onClick={() =>
                        onStagedDocsChange(
                          stagedDocs.filter((item) => item.localId !== s.localId)
                        )
                      }
                    />
                  )}
                </HStack>
              ))}
            </HStack>
          </VStack>
        )}

        <DocumentPreviewModal
          token={token}
          doc={previewDoc}
          stagedDataUrl={previewStaged?.dataUrl ?? null}
          stagedTitle={previewStaged?.doc_title ?? null}
          stagedMimeType={previewStaged?.mime_type ?? null}
          onClose={() => {
            setPreviewDoc(null);
            setPreviewStaged(null);
          }}
        />
      </VStack>
    </Card>
  );
}
