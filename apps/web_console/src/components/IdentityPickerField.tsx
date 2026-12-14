import { useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { HStack } from "@astryxdesign/core/HStack";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest } from "../api/client";
import type { IdentityDetailResponse } from "../api/types";
import { humanCategoryLabel } from "../utils/humanLabels";
import { SearchIcon } from "./Icons";

interface IdentityPickerFieldProps {
  label: string;
  value: string;
  onChange: (identityId: string, picked?: IdentityDetailResponse) => void;
  token: string;
  isRequired?: boolean;
  isOptional?: boolean;
  placeholder?: string;
  searchFirstMode?: boolean;
  allowManualUuid?: boolean;
  selectedIdentity?: IdentityDetailResponse | null;
}

export function IdentityPickerField({
  label,
  value,
  onChange,
  token,
  isRequired = false,
  isOptional = false,
  placeholder = "Search by name, Service No, or Pass No...",
  searchFirstMode = false,
  allowManualUuid = false,
  selectedIdentity = null,
}: IdentityPickerFieldProps) {
  const [searchTerm, setSearchTerm] = useState("");
  const [matches, setMatches] = useState<IdentityDetailResponse[]>([]);
  const [searching, setSearching] = useState(false);
  const [hasSearched, setHasSearched] = useState(false);
  const [pickedCache, setPickedCache] = useState<IdentityDetailResponse | null>(
    null
  );
  const [showUuidInput, setShowUuidInput] = useState(false);

  const activePicked =
    selectedIdentity ?? (pickedCache?.id === value ? pickedCache : null);

  async function runLookup(rawInput?: string) {
    const q = (rawInput ?? searchTerm).trim();
    if (!q) {
      setMatches([]);
      setHasSearched(false);
      return;
    }
    setSearching(true);
    try {
      const upper = q.toUpperCase();
      const [byServiceNo, byPass, byName] = await Promise.all([
        apiRequest<IdentityDetailResponse[]>("/api/v1/identities", {
          token,
          params: { service_or_emp_no: upper, limit: 6 },
        }).catch(() => []),
        apiRequest<IdentityDetailResponse[]>("/api/v1/identities", {
          token,
          params: { display_pass_code: upper, limit: 6 },
        }).catch(() => []),
        apiRequest<IdentityDetailResponse[]>("/api/v1/identities", {
          token,
          params: { full_name: q, limit: 6 },
        }).catch(() => []),
      ]);
      const seen = new Set<string>();
      const merged: IdentityDetailResponse[] = [];
      for (const item of [...byServiceNo, ...byPass, ...byName]) {
        if (!seen.has(item.id)) {
          seen.add(item.id);
          merged.push(item);
        }
      }
      setMatches(merged);
      setHasSearched(true);
    } finally {
      setSearching(false);
    }
  }

  useEffect(() => {
    if (!searchFirstMode) return;
    const trimmed = searchTerm.trim();
    if (trimmed.length < 2) {
      setMatches([]);
      setHasSearched(false);
      return;
    }
    const timer = window.setTimeout(() => {
      void runLookup(trimmed);
    }, 220);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchTerm, searchFirstMode, token]);

  function handleSelectMatch(m: IdentityDetailResponse) {
    setPickedCache(m);
    onChange(m.id, m);
    setMatches([]);
    setSearchTerm("");
    setHasSearched(false);
  }

  if (searchFirstMode) {
    return (
      <VStack gap={2}>
        {activePicked && value ? (
          <Banner
            status="success"
            collapsible={false}
            title={`Linked Employee: ${
              activePicked.rank_or_title ? `${activePicked.rank_or_title} ` : ""
            }${activePicked.full_name} (${
              activePicked.service_or_emp_no ?? activePicked.display_pass_code
            })`}
            description={[
              humanCategoryLabel(activePicked.category),
              activePicked.unit_or_org ? `Unit: ${activePicked.unit_or_org}` : null,
              activePicked.quarter_or_address
                ? `Qtr/Addr: ${activePicked.quarter_or_address}`
                : null,
            ]
              .filter(Boolean)
              .join(" · ")}
            endContent={
              <Button
                size="sm"
                variant="secondary"
                label="Change Employee"
                onClick={() => {
                  setPickedCache(null);
                  onChange("");
                }}
              />
            }
          />
        ) : (
          <VStack gap={1.5}>
            <HStack gap={1.5} vAlign="end">
              <TextInput
                label={label}
                isRequired={isRequired}
                isOptional={isOptional}
                value={searchTerm}
                onChange={setSearchTerm}
                onEnter={() => void runLookup()}
                placeholder={placeholder}
                hasClear
              />
              <Button
                size="md"
                variant="secondary"
                icon={<SearchIcon width={14} height={14} />}
                label={searching ? "Searching..." : "Search"}
                isLoading={searching}
                onClick={() => void runLookup()}
              />
              {allowManualUuid && (
                <Button
                  size="md"
                  variant="ghost"
                  label={showUuidInput ? "Hide UUID" : "Enter UUID"}
                  onClick={() => setShowUuidInput((prev) => !prev)}
                />
              )}
            </HStack>

            {allowManualUuid && showUuidInput && (
              <TextInput
                label="Manual Sponsor Identity UUID"
                size="sm"
                value={value}
                onChange={(v) => onChange(v)}
                placeholder="Paste Sponsor Identity UUID directly..."
                hasClear
              />
            )}

            {matches.length > 0 && (
              <Card padding={2} variant="muted">
                <VStack gap={1.5}>
                  <Text type="supporting" color="secondary" weight="semibold">
                    Matching Station Employees ({matches.length}) — click Select to link
                  </Text>
                  {matches.map((m) => (
                    <HStack
                      key={m.id}
                      hAlign="between"
                      vAlign="center"
                      gap={2}
                      wrap="wrap"
                    >
                      <VStack gap={0.5}>
                        <HStack gap={1.5} vAlign="center" wrap="wrap">
                          <Text type="code" weight="bold">
                            {m.service_or_emp_no ?? m.display_pass_code}
                          </Text>
                          <Text weight="semibold" size="sm">
                            {m.rank_or_title ? `${m.rank_or_title} ` : ""}
                            {m.full_name}
                          </Text>
                          <Badge
                            variant="neutral"
                            label={humanCategoryLabel(m.category)}
                          />
                        </HStack>
                        <Text type="supporting" color="secondary">
                          {m.unit_or_org ? `Unit: ${m.unit_or_org}` : "Station Unit Unspecified"}
                          {m.quarter_or_address ? ` · Qtr/Addr: ${m.quarter_or_address}` : ""}
                        </Text>
                      </VStack>
                      <Button
                        size="sm"
                        variant="primary"
                        label="Select"
                        onClick={() => handleSelectMatch(m)}
                      />
                    </HStack>
                  ))}
                </VStack>
              </Card>
            )}

            {hasSearched && !searching && matches.length === 0 && (
              <Text type="supporting" color="secondary">
                No enrolled employee matched "{searchTerm.trim()}". Verify the Service / ID No or full name.
              </Text>
            )}
          </VStack>
        )}
      </VStack>
    );
  }

  return (
    <VStack gap={1.5}>
      <TextInput
        label={label}
        value={value}
        onChange={(v) => onChange(v)}
        isRequired={isRequired}
        isOptional={isOptional}
        placeholder={placeholder}
        hasClear
      />
      <HStack gap={1.5} vAlign="end">
        <TextInput
          label={`Quick Lookup (${label})`}
          isLabelHidden
          size="sm"
          value={searchTerm}
          onChange={setSearchTerm}
          onEnter={() => void runLookup()}
          placeholder="Find by ID No, Pass Code (e.g. 28491-F), or Name..."
        />
        <Button
          size="sm"
          variant="secondary"
          icon={<SearchIcon width={14} height={14} />}
          label={searching ? "Finding..." : "Find"}
          isLoading={searching}
          onClick={() => void runLookup()}
        />
      </HStack>
      {matches.length > 0 && (
        <Card padding={2} variant="muted">
          <VStack gap={1}>
            {matches.map((m) => (
              <HStack
                key={m.id}
                hAlign="between"
                vAlign="center"
                gap={2}
                wrap="wrap"
              >
                <Text size="sm">
                  <Text type="code" weight="bold">
                    {m.service_or_emp_no ?? m.display_pass_code}
                  </Text>{" "}
                  {m.rank_or_title ? `${m.rank_or_title} ` : ""}
                  {m.full_name}{" "}
                  <Badge variant="neutral" label={humanCategoryLabel(m.category)} />
                </Text>
                <Button
                  size="sm"
                  variant="primary"
                  label="Select"
                  onClick={() => handleSelectMatch(m)}
                />
              </HStack>
            ))}
          </VStack>
        </Card>
      )}
    </VStack>
  );
}
