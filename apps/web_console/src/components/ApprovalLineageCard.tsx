import { Badge } from "@astryxdesign/core/Badge";
import { Card } from "@astryxdesign/core/Card";
import { Divider } from "@astryxdesign/core/Divider";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { formatIstTimestamp } from "../api/client";
import type { ApprovalLineageSummary } from "../api/types";
import { SPONSOR_TYPE_LABELS } from "../utils/humanLabels";
import { ShieldIcon } from "./Icons";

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
  const isMultiQuarter = lineage.active_sponsors.length > 1;

  return (
    <section className="afs-lineage-seal" aria-label={title}>
      <VStack gap={3}>
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
          <HStack gap={2} vAlign="center">
            <ShieldIcon width={16} height={16} />
            <Heading level={4}>{title}</Heading>
          </HStack>
          <HStack gap={2} vAlign="center">
            {isMultiQuarter && (
              <Badge
                variant="purple"
                label={`Multi-Quarter (${lineage.active_sponsors.length} houses)`}
              />
            )}
            {qrVersion !== undefined && qrVersion !== null && (
              <Badge variant="blue" label={`QR Slip v${qrVersion}`} />
            )}
          </HStack>
        </HStack>

        <Divider />

        <Grid columns={{ minWidth: 210 }} gap={3}>
          <Card padding={3}>
            <VStack gap={1.5}>
              <Text type="supporting" weight="bold">
                VERIFIED &amp; APPROVED BY
              </Text>
              <Text weight="bold">
                {created.approver_rank} {created.approver_full_name}
              </Text>
              <Text type="code" color="secondary">
                Service No: {created.approver_service_no}
              </Text>
              <HStack gap={1.5} wrap="wrap" vAlign="center">
                <StatusDot variant="success" label="Biometric verified" />
                <Badge variant="green" label={created.verify_method} />
                <Badge
                  variant="neutral"
                  label={`${created.device_display_name} (${created.device_serial})`}
                />
              </HStack>
              <Text type="supporting" color="secondary">
                {formatIstTimestamp(created.approved_at)}
              </Text>
            </VStack>
          </Card>

          <Card padding={3}>
            <VStack gap={1.5}>
              <Text type="supporting" weight="bold">
                LAST RENEWED / EXTENDED BY
              </Text>
              {renewed ? (
                <>
                  <Text weight="bold">
                    {renewed.approver_rank} {renewed.approver_full_name}
                  </Text>
                  <Text type="code" color="secondary">
                    Service No: {renewed.approver_service_no}
                  </Text>
                  <HStack gap={1.5} wrap="wrap" vAlign="center">
                    <StatusDot variant="accent" label="Renewal biometric verified" />
                    <Badge variant="blue" label={renewed.verify_method} />
                    <Badge
                      variant="neutral"
                      label={`${renewed.device_display_name} (${renewed.device_serial})`}
                    />
                  </HStack>
                  <Text type="supporting" color="secondary">
                    {formatIstTimestamp(renewed.approved_at)}
                  </Text>
                </>
              ) : (
                <Text type="supporting" color="secondary">
                  Original Issue — No Renewals Recorded Yet
                </Text>
              )}
            </VStack>
          </Card>

          <Card padding={3}>
            <VStack gap={1.5}>
              <Text type="supporting" weight="bold">
                ACCOUNTABLE SPONSOR(S) &amp; QUARTERS
              </Text>
              {lineage.active_sponsors.length > 0 ? (
                <VStack gap={2}>
                  {lineage.active_sponsors.map((sp) => (
                    <VStack key={sp.link_id} gap={1}>
                      <Text weight="semibold">
                        {sp.sponsor_rank_or_title
                          ? `${sp.sponsor_rank_or_title} `
                          : ""}
                        {sp.sponsor_full_name}{" "}
                        <Text type="code" color="secondary">
                          ({sp.sponsor_display_pass_code})
                        </Text>
                      </Text>
                      <HStack gap={1} wrap="wrap">
                        <Badge
                          variant="neutral"
                          label={`${sp.relationship_label} · ${SPONSOR_TYPE_LABELS[sp.sponsor_type] ?? sp.sponsor_type}`}
                        />
                        {sp.quarter_no && (
                          <Badge variant="cyan" label={`Qtr: ${sp.quarter_no}`} />
                        )}
                        {sp.is_primary_sponsor && (
                          <Badge variant="green" label="PRIMARY" />
                        )}
                      </HStack>
                    </VStack>
                  ))}
                </VStack>
              ) : lineage.sponsor_full_name || lineage.sponsor_service_no ? (
                <Text weight="semibold">
                  {lineage.sponsor_full_name ?? "Sponsor"}{" "}
                  {lineage.sponsor_service_no && (
                    <Text type="code" color="secondary">
                      ({lineage.sponsor_service_no})
                    </Text>
                  )}
                </Text>
              ) : (
                <Text type="supporting" color="secondary">
                  Self-Sponsored / Master Station Account
                </Text>
              )}

              {lineage.linked_dependents && lineage.linked_dependents.length > 0 && (
                <>
                  <Divider />
                  <Text type="supporting" weight="bold">
                    LINKED SPOUSE / DEPENDENTS / BRANCH STAFF
                  </Text>
                  <VStack gap={1.5}>
                    {lineage.linked_dependents.map((dep) => (
                      <VStack key={dep.link_id} gap={0.5}>
                        <Text weight="semibold">
                          {dep.sponsor_rank_or_title
                            ? `${dep.sponsor_rank_or_title} `
                            : ""}
                          {dep.sponsor_full_name}{" "}
                          <Text type="code" color="secondary">
                            ({dep.sponsor_display_pass_code})
                          </Text>
                        </Text>
                        <HStack gap={1} wrap="wrap">
                          <Badge variant="blue" label={dep.relationship_label} />
                          {dep.quarter_no && (
                            <Badge variant="cyan" label={`Qtr: ${dep.quarter_no}`} />
                          )}
                        </HStack>
                      </VStack>
                    ))}
                  </VStack>
                </>
              )}
            </VStack>
          </Card>
        </Grid>
      </VStack>
    </section>
  );
}
