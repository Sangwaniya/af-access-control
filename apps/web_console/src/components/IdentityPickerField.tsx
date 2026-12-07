import { useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { HStack } from "@astryxdesign/core/HStack";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest } from "../api/client";
import type { IdentityDetailResponse } from "../api/types";
import { humanCategoryLabel } from "../utils/humanLabels";

interface IdentityPickerFieldProps {
  label: string;
  value: string;
  onChange: (identityId: string, picked?: IdentityDetailResponse) => void;
  token: string;
  isRequired?: boolean;
  isOptional?: boolean;
  placeholder?: string;
}

export function IdentityPickerField({
  label,
  value,
  onChange,
  token,
  isRequired = false,
  isOptional = false,
  placeholder = "Paste Identity UUID or search by name/pass...",
}: IdentityPickerFieldProps) {
  const [searchTerm, setSearchTerm] = useState("");
  const [matches, setMatches] = useState<IdentityDetailResponse[]>([]);
  const [searching, setSearching] = useState(false);

  async function runLookup() {
    const q = searchTerm.trim();
    if (!q) {
      setMatches([]);
      return;
    }
    setSearching(true);
    try {
      const [byName, byPass] = await Promise.all([
        apiRequest<IdentityDetailResponse[]>("/api/v1/identities", {
          token,
          params: { full_name: q, limit: 6 },
        }).catch(() => []),
        apiRequest<IdentityDetailResponse[]>("/api/v1/identities", {
          token,
          params: { display_pass_code: q.toUpperCase(), limit: 4 },
        }).catch(() => []),
      ]);
      const seen = new Set<string>();
      const merged: IdentityDetailResponse[] = [];
      for (const item of [...byPass, ...byName]) {
        if (!seen.has(item.id)) {
          seen.add(item.id);
          merged.push(item);
        }
      }
      setMatches(merged);
    } finally {
      setSearching(false);
    }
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
          placeholder="Find by Name or Pass Code (e.g. 28491-F)..."
        />
        <Button
          size="sm"
          variant="secondary"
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
                    {m.display_pass_code}
                  </Text>{" "}
                  {m.rank_or_title ? `${m.rank_or_title} ` : ""}
                  {m.full_name}{" "}
                  <Badge variant="neutral" label={humanCategoryLabel(m.category)} />
                </Text>
                <Button
                  size="sm"
                  variant="primary"
                  label="Select"
                  onClick={() => {
                    onChange(m.id, m);
                    setMatches([]);
                    setSearchTerm("");
                  }}
                />
              </HStack>
            ))}
          </VStack>
        </Card>
      )}
    </VStack>
  );
}
