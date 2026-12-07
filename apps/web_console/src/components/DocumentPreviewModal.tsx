import { useEffect, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Spinner } from "@astryxdesign/core/Spinner";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequestBlob } from "../api/client";
import type { IdentityDocumentSummaryResponse } from "../api/types";
import { formatOperatorError } from "./FeedbackBanner";

interface DocumentPreviewModalProps {
  token: string;
  doc: IdentityDocumentSummaryResponse | null;
  stagedDataUrl?: string | null;
  stagedTitle?: string | null;
  stagedMimeType?: string | null;
  onClose: () => void;
}

export function DocumentPreviewModal({
  token,
  doc,
  stagedDataUrl = null,
  stagedTitle = null,
  stagedMimeType = null,
  onClose,
}: DocumentPreviewModalProps) {
  const isOpen = Boolean(doc || stagedDataUrl);
  const [objectUrl, setObjectUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    let createdUrl: string | null = null;
    setErrorMsg(null);
    setObjectUrl(null);

    if (!doc) {
      return () => undefined;
    }

    setLoading(true);
    void apiRequestBlob(
      `/api/v1/identities/${doc.identity_id}/documents/${doc.id}/content`,
      { token }
    )
      .then((blob) => {
        if (!active) return;
        createdUrl = URL.createObjectURL(blob);
        setObjectUrl(createdUrl);
      })
      .catch((err) => {
        if (active) {
          setErrorMsg(formatOperatorError(err, "Failed to decrypt supporting document"));
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
      if (createdUrl) {
        URL.revokeObjectURL(createdUrl);
      }
    };
  }, [doc, token]);

  const effectiveUrl = stagedDataUrl ?? objectUrl;
  const effectiveMime = doc?.mime_type ?? stagedMimeType ?? "";
  const effectiveTitle = doc?.doc_title ?? stagedTitle ?? "Supporting Document Preview";
  const isPdf = effectiveMime === "application/pdf";

  return (
    <Dialog
      isOpen={isOpen}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      width={780}
      maxHeight="85dvh"
    >
      <Layout
        header={
          <LayoutHeader hasDivider>
            <DialogHeader
              title={effectiveTitle}
              subtitle={
                doc
                  ? `${doc.original_filename} · ${(doc.byte_size / 1024).toFixed(1)} KB · Uploaded by ${doc.uploaded_by_service_no}`
                  : "Staged attachment (will upload encrypted on Pass submission)"
              }
              onOpenChange={(open) => {
                if (!open) onClose();
              }}
            />
          </LayoutHeader>
        }
        content={
          <LayoutContent>
            <VStack gap={3}>
              {errorMsg && (
                <Banner status="error" title="Preview Failed" description={errorMsg} />
              )}
              {loading && (
                <HStack gap={2} vAlign="center">
                  <Spinner size="sm" label="Decrypting document from CryptoVault" />
                  <Text type="supporting" color="secondary">
                    Decrypting AES-256-GCM supporting document offline...
                  </Text>
                </HStack>
              )}
              {effectiveUrl && !loading && (
                isPdf ? (
                  <iframe
                    src={effectiveUrl}
                    title={effectiveTitle}
                    style={{
                      width: "100%",
                      height: "56dvh",
                      border: "1px solid var(--color-border, #334155)",
                      borderRadius: "8px",
                    }}
                  />
                ) : (
                  <img
                    src={effectiveUrl}
                    alt={effectiveTitle}
                    style={{
                      maxWidth: "100%",
                      maxHeight: "62dvh",
                      objectFit: "contain",
                      borderRadius: "8px",
                      border: "1px solid var(--color-border, #334155)",
                    }}
                  />
                )
              )}
              <HStack hAlign="end" gap={2}>
                {effectiveUrl && (
                  <a
                    href={effectiveUrl}
                    download={doc?.original_filename ?? "supporting_document"}
                    style={{ textDecoration: "none" }}
                  >
                    <Button size="sm" variant="secondary" label="Download Copy" />
                  </a>
                )}
                <Button size="sm" variant="primary" label="Close Preview" onClick={onClose} />
              </HStack>
            </VStack>
          </LayoutContent>
        }
      />
    </Dialog>
  );
}
