import { useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { FileInput } from "@astryxdesign/core/FileInput";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import {
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest } from "../api/client";
import type { ExcelBulkImportResponse } from "../api/types";
import { downloadExcelFile, readFileAsBase64 } from "../utils/formTemplates";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { DownloadIcon, UploadIcon } from "./Icons";

interface ExcelTemplateToolbarProps {
  templateKey: string;
  templateTitle: string;
  token: string;
  canImport?: boolean;
  canExport?: boolean;
  onImportCompleted?: () => Promise<void> | void;
}

export function ExcelTemplateToolbar({
  templateKey,
  templateTitle,
  token,
  canImport = true,
  canExport = true,
  onImportCompleted,
}: ExcelTemplateToolbarProps) {
  const [busyAction, setBusyAction] = useState<"TEMPLATE" | "EXPORT" | "IMPORT" | null>(
    null
  );
  const [importOpen, setImportOpen] = useState(false);
  const [selectedFile, setSelectedFile] = useState<File | File[] | null>(null);
  const [importReport, setImportReport] = useState<ExcelBulkImportResponse | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  async function handleDownloadTemplate() {
    setErrorMsg(null);
    setStatusMsg(null);
    setBusyAction("TEMPLATE");
    try {
      const safeKey = templateKey.toLowerCase();
      await downloadExcelFile(
        `/api/v1/forms/templates/${encodeURIComponent(templateKey)}/excel-template`,
        token,
        `afs_sulur_${safeKey}_template.xlsx`
      );
      setStatusMsg(`Downloaded Excel template (.xlsx) for ${templateTitle}.`);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to download Excel template"));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleExportRecords() {
    setErrorMsg(null);
    setStatusMsg(null);
    setBusyAction("EXPORT");
    try {
      const safeKey = templateKey.toLowerCase();
      await downloadExcelFile(
        `/api/v1/forms/templates/${encodeURIComponent(templateKey)}/export.xlsx`,
        token,
        `afs_sulur_${safeKey}_records.xlsx`
      );
      setStatusMsg(`Exported records to Excel (.xlsx) using ${templateTitle} columns.`);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to export Excel records"));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleRunImport() {
    const file = Array.isArray(selectedFile) ? selectedFile[0] : selectedFile;
    if (!file) {
      setErrorMsg("Choose a filled .xlsx workbook before starting import.");
      return;
    }
    setErrorMsg(null);
    setImportReport(null);
    setBusyAction("IMPORT");
    try {
      const { b64 } = await readFileAsBase64(file);
      const report = await apiRequest<ExcelBulkImportResponse>(
        `/api/v1/forms/templates/${encodeURIComponent(templateKey)}/excel-import`,
        {
          method: "POST",
          token,
          body: {
            filename: file.name,
            content_b64: b64,
          },
        }
      );
      setImportReport(report);
      if (report.created_count > 0) {
        await onImportCompleted?.();
      }
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Excel bulk import failed"));
    } finally {
      setBusyAction(null);
    }
  }

  return (
    <VStack gap={1.5}>
      <HStack gap={1.5} wrap="wrap" vAlign="center">
        <Button
          size="sm"
          variant="secondary"
          icon={<DownloadIcon width={14} height={14} />}
          label="Download Excel Template (.xlsx)"
          isLoading={busyAction === "TEMPLATE"}
          onClick={() => void handleDownloadTemplate()}
        />
        {canExport && (
          <Button
            size="sm"
            variant="secondary"
            icon={<DownloadIcon width={14} height={14} />}
            label="Export Records (.xlsx)"
            isLoading={busyAction === "EXPORT"}
            onClick={() => void handleExportRecords()}
          />
        )}
        {canImport && (
          <Button
            size="sm"
            variant="secondary"
            icon={<UploadIcon width={14} height={14} />}
            label="Bulk Import Excel (.xlsx)"
            onClick={() => {
              setErrorMsg(null);
              setImportReport(null);
              setSelectedFile(null);
              setImportOpen(true);
            }}
          />
        )}
      </HStack>

      {(statusMsg || (!importOpen && errorMsg)) && (
        <FeedbackBanner
          statusMsg={statusMsg}
          errorMsg={!importOpen ? errorMsg : null}
          onDismissStatus={() => setStatusMsg(null)}
          onDismissError={() => setErrorMsg(null)}
        />
      )}

      <Dialog
        isOpen={importOpen}
        onOpenChange={(open) => {
          if (!open) setImportOpen(false);
        }}
        aria-label={`Bulk Import Excel — ${templateTitle}`}
      >
        <Layout
          header={
            <DialogHeader
              title={`Bulk Import Excel (.xlsx) — ${templateTitle}`}
              onOpenChange={(open) => {
                if (!open) setImportOpen(false);
              }}
            />
          }
          footer={
            <LayoutFooter>
              <HStack gap={2} hAlign="end">
                <Button
                  variant="ghost"
                  label="Close"
                  onClick={() => setImportOpen(false)}
                />
                <Button
                  variant="primary"
                  label="Import Valid Rows"
                  isLoading={busyAction === "IMPORT"}
                  isDisabled={!selectedFile}
                  onClick={() => void handleRunImport()}
                />
              </HStack>
            </LayoutFooter>
          }
        >
          <LayoutContent>
            <VStack gap={3}>
              <Banner
                status="info"
                title="Row-by-Row Validation & Deferred FRT Capture"
                description="Valid rows are created immediately in PostgreSQL and queued for FRT capture later. Any row with missing required values or invalid formats reports its exact error without blocking other valid rows."
                collapsible={false}
              />

              <FeedbackBanner
                errorMsg={errorMsg}
                onDismissError={() => setErrorMsg(null)}
              />

              <FileInput
                label="Select Filled .xlsx Workbook"
                description="Download the template above first so headers, dropdown options, and date formats match this form."
                accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                maxSize={5_242_880}
                value={selectedFile}
                onChange={(val) => {
                  setSelectedFile(val);
                  setErrorMsg(null);
                }}
              />

              {importReport && (
                <VStack gap={2}>
                  <HStack gap={2} wrap="wrap" vAlign="center">
                    <Badge label={`Total Rows: ${importReport.total_rows}`} variant="neutral" />
                    <Badge
                      label={`Created: ${importReport.created_count}`}
                      variant="green"
                    />
                    <Badge
                      label={`Errors: ${importReport.error_count}`}
                      variant={importReport.error_count > 0 ? "red" : "green"}
                    />
                  </HStack>

                  {importReport.rows.length > 0 && (
                    <Table density="compact" hasHover>
                      <TableHeader>
                        <TableRow>
                          <TableHeaderCell>Excel Row</TableHeaderCell>
                          <TableHeaderCell>Status</TableHeaderCell>
                          <TableHeaderCell>Created Pass / Code</TableHeaderCell>
                          <TableHeaderCell>Details</TableHeaderCell>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {importReport.rows.map((row) => (
                          <TableRow key={row.row_number}>
                            <TableCell>{`Row ${row.row_number}`}</TableCell>
                            <TableCell>
                              <Badge
                                label={row.status}
                                variant={row.status === "CREATED" ? "green" : "red"}
                              />
                            </TableCell>
                            <TableCell>
                              <Text type="code">{row.identifier ?? "—"}</Text>
                            </TableCell>
                            <TableCell>
                              <Text
                                type="supporting"
                                color={row.status === "ERROR" ? "primary" : "secondary"}
                              >
                                {row.error_detail ?? "Imported (FRT & attachments can be added later)"}
                              </Text>
                            </TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  )}
                </VStack>
              )}
            </VStack>
          </LayoutContent>
        </Layout>
      </Dialog>
    </VStack>
  );
}
