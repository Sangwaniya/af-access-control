import { useState, type FormEvent } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Center } from "@astryxdesign/core/Center";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import {
  apiRequest,
  setStoredOperatorToken,
} from "../api/client";
import type { OperatorLoginResponse } from "../api/types";
import type { ColorMode } from "../components/ConsoleProviders";
import { formatOperatorError } from "../components/FeedbackBanner";
import { MoonIcon, ShieldIcon, SunIcon } from "../components/Icons";

interface LoginScreenProps {
  onLoginSuccess: (loginData: OperatorLoginResponse) => void;
  colorMode?: ColorMode;
  onToggleColorMode?: () => void;
}

export function LoginScreen({
  onLoginSuccess,
  colorMode = "dark",
  onToggleColorMode,
}: LoginScreenProps) {
  const [serviceNo, setServiceNo] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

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
          </VStack>
        </Card>
      </VStack>
    </Center>
  );
}
