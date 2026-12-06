import { formatIstTimestamp } from "../api/client";
import type { ApprovalLineageSummary } from "../api/types";

interface ApprovalLineageCardProps {
  lineage: ApprovalLineageSummary;
  title?: string;
  qrVersion?: number | null;
}

export function ApprovalLineageCard({
  lineage,
  title = "Permanent Approval & Renewal Lineage",
  qrVersion,
}: ApprovalLineageCardProps) {
  const created = lineage.created_approval;
  const renewed = lineage.last_renewal_approval;

  return (
    <section className="lineage-card" aria-label={title}>
      <div className="lineage-header">
        <h4 className="lineage-title">{title}</h4>
        {qrVersion !== undefined && qrVersion !== null && (
          <span className="badge badge-sky mono">QR Slip v{qrVersion}</span>
        )}
      </div>

      <div className="lineage-grid">
        <div className="lineage-block">
          <div className="lineage-block-label">Approved &amp; Created By</div>
          <div>
            <strong>
              {created.approver_rank} {created.approver_full_name}
            </strong>{" "}
            <span className="mono">({created.approver_service_no})</span>
          </div>
          <div className="row-actions" style={{ marginTop: "0.35rem" }}>
            <span className="badge badge-green">{created.verify_method}</span>
            <span className="badge badge-neutral">
              {created.device_display_name} ({created.device_serial})
            </span>
          </div>
          <div style={{ marginTop: "0.3rem", color: "var(--text-muted)" }}>
            {formatIstTimestamp(created.approved_at)}
          </div>
        </div>

        <div className="lineage-block">
          <div className="lineage-block-label">Last Renewed / Extended By</div>
          {renewed ? (
            <>
              <div>
                <strong>
                  {renewed.approver_rank} {renewed.approver_full_name}
                </strong>{" "}
                <span className="mono">({renewed.approver_service_no})</span>
              </div>
              <div className="row-actions" style={{ marginTop: "0.35rem" }}>
                <span className="badge badge-sky">{renewed.verify_method}</span>
                <span className="badge badge-neutral">
                  {renewed.device_display_name} ({renewed.device_serial})
                </span>
              </div>
              <div style={{ marginTop: "0.3rem", color: "var(--text-muted)" }}>
                {formatIstTimestamp(renewed.approved_at)}
              </div>
            </>
          ) : (
            <div style={{ color: "var(--text-muted)" }}>
              Initial Issue (No subsequent renewals recorded)
            </div>
          )}
        </div>

        <div className="lineage-block">
          <div className="lineage-block-label">Accountable Sponsor(s)</div>
          {lineage.active_sponsors.length > 0 ? (
            <div style={{ display: "flex", flexDirection: "column", gap: "0.4rem" }}>
              {lineage.active_sponsors.map((sp) => (
                <div key={sp.link_id}>
                  <div>
                    <strong>
                      {sp.sponsor_rank_or_title ? `${sp.sponsor_rank_or_title} ` : ""}
                      {sp.sponsor_full_name}
                    </strong>{" "}
                    <span className="mono">({sp.sponsor_display_pass_code})</span>
                  </div>
                  <div className="row-actions" style={{ marginTop: "0.2rem" }}>
                    <span className="badge badge-neutral">{sp.relationship_label}</span>
                    {sp.quarter_no && (
                      <span className="badge badge-sky">Qtr: {sp.quarter_no}</span>
                    )}
                    {sp.is_primary_sponsor && (
                      <span className="badge badge-green">PRIMARY</span>
                    )}
                  </div>
                </div>
              ))}
            </div>
          ) : lineage.sponsor_full_name || lineage.sponsor_service_no ? (
            <div>
              <strong>{lineage.sponsor_full_name ?? "Sponsor"}</strong>{" "}
              {lineage.sponsor_service_no && (
                <span className="mono">({lineage.sponsor_service_no})</span>
              )}
            </div>
          ) : (
            <div style={{ color: "var(--text-muted)" }}>
              Self-Sponsored / Master Station Account
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
