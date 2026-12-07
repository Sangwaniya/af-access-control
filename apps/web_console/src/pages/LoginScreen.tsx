import { useState, type FormEvent } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Center } from "@astryxdesign/core/Center";
import { Divider } from "@astryxdesign/core/Divider";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Selector } from "@astryxdesign/core/Selector";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import {
  apiRequest,
  setStoredKioskToken,
  setStoredOperatorToken,
} from "../api/client";
import { STATION_GATES, type OperatorLoginResponse } from "../api/types";
import type { ColorMode } from "../components/ConsoleProviders";
import { formatOperatorError } from "../components/FeedbackBanner";
import { MoonIcon, ShieldIcon, SunIcon, TvIcon } from "../components/Icons";
import { humanGateLabel } from "../utils/humanLabels";

interface LoginScreenProps {
  onLoginSuccess: (loginData: OperatorLoginResponse) => void;
  onOpenWall: (gateId: string) => void;
  colorMode?: ColorMode;
  onToggleColorMode?: () => void;
}

export function LoginScreen({
  onLoginSuccess,
  onOpenWall,
  colorMode = "dark",
  onToggleColorMode,
}: LoginScreenProps) {
  const [serviceNo, setServiceNo] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [kioskGateId, setKioskGateId] = useState<string>("G2_MAIN");
  const [kioskTokenInput, setKioskTokenInput] = useState<string>("");

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    setLoading(true);
    try {
      const data = await apiRequest<OperatorLoginResponse>("/api/v1/auth/login", {
        method: "POST",
        token: null,
        body: {
          service_no: serviceNo.trim(),
          password,
        },
      });
      setStoredOperatorToken(data.access_token);
      onLoginSuccess(data);
    } catch (err) {
      setErrorMsg(
        formatOperatorError(
          err,
          "Authentication failed — check service number and password"
        )
      );
    } finally {
      setLoading(false);
    }
  }

  function handleLaunchWall(e: FormEvent) {
    e.preventDefault();
    if (kioskTokenInput.trim()) {
      setStoredKioskToken(kioskGateId, kioskTokenInput.trim());
    }
    onOpenWall(kioskGateId);
  }

  return (
    <Center padding={6} minHeight="100vh" role="main">
      <VStack gap={4} width="100%" maxWidth={480}>
        <VStack gap={2} hAlign="center">
          <HStack gap={2} vAlign="center" wrap="wrap" hAlign="center">
            <ShieldIcon width={28} height={28} />
            {onToggleColorMode && (
              <Button
                size="sm"
                variant="secondary"
                icon={
                  colorMode === "dark" ? (
                    <SunIcon width={14} height={14} />
                  ) : (
                    <MoonIcon width={14} height={14} />
                  )
                }
                label={colorMode === "dark" ? "Lite Mode" : "Dark Mode"}
                onClick={onToggleColorMode}
              />
            )}
          </HStack>
          <Heading level={1}>Trident Access Management</Heading>
          <Text type="supporting" color="secondary">
            Unified Biometric, ANPR &amp; Visitor Command Console
          </Text>
        </VStack>

        <Card padding={6} width="100%" elevation="med">
          <VStack gap={4}>
            <form onSubmit={(e) => void handleSubmit(e)}>
              <VStack gap={3}>
                <Heading level={3}>Station Operator Sign-In</Heading>
                <TextInput
                  label="Operator Service Number"
                  value={serviceNo}
                  onChange={setServiceNo}
                  placeholder="e.g. CMD-ADMIN"
                  isRequired
                  autoComplete="username"
                  hasAutoFocus
                />
                <TextInput
                  label="Password"
                  type="password"
                  value={password}
                  onChange={setPassword}
                  placeholder="Enter station password"
                  isRequired
                  autoComplete="current-password"
                />

                {errorMsg && (
                  <Banner status="error" title={errorMsg} collapsible={false} />
                )}

                <Button
                  type="submit"
                  variant="primary"
                  width="100%"
                  isLoading={loading}
                  isDisabled={loading}
                  label={
                    loading
                      ? "Authenticating..."
                      : "Sign In to Station Console"
                  }
                />
              </VStack>
            </form>

            <Divider label="55&quot; HDMI-2 Smart TV Kiosk" />

            <form onSubmit={handleLaunchWall}>
              <VStack gap={3}>
                <Grid columns={{ minWidth: 180 }} gap={2}>
                  <Selector
                    label="Gate Display"
                    value={kioskGateId}
                    options={STATION_GATES.map((g) => ({
                      value: g,
                      label: humanGateLabel(g),
                    }))}
                    onChange={(v) => {
                      if (v) setKioskGateId(v);
                    }}
                  />
                  <TextInput
                    label="WALL_KIOSK Token"
                    type="password"
                    value={kioskTokenInput}
                    onChange={setKioskTokenInput}
                    placeholder="Optional kiosk token (afsk1....)"
                  />
                </Grid>
                <Button
                  type="submit"
                  variant="secondary"
                  size="sm"
                  width="100%"
                  icon={<TvIcon width={15} height={15} />}
                  label={`Open Gate TV Wall (/wall/${kioskGateId})`}
                />
              </VStack>
            </form>
          </VStack>
        </Card>
      </VStack>
    </Center>
  );
}
