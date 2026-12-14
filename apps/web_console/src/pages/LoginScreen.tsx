import { useEffect, useState, type FormEvent } from "react";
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
import { MoonIcon, SunIcon } from "../components/Icons";
import { HudFrame } from "../components/iaf/HudFrame";
import { IafFooter } from "../components/iaf/IafFooter";
import { Reveal } from "../components/iaf/Reveal";
import { TejasHeritageStrip } from "../components/iaf/TejasHeritageStrip";
import { TricolourWipe } from "../components/iaf/TricolourWipe";

interface LoginScreenProps {
  onLoginSuccess: (loginData: OperatorLoginResponse) => void;
  colorMode?: ColorMode;
  onToggleColorMode?: () => void;
  redirectNotice?: string;
}

const LOGIN_HERO_PHOTOS = [
  {
    base: "/images/tejas/tejas-sq18-flight",
    alt: "HAL Tejas LA-5018 of No. 18 Squadron Flying Bullets in flight",
  },
  {
    base: "/images/tejas/tejas-sq45-flight",
    alt: "HAL Tejas of No. 45 Squadron Flying Daggers in flight",
  },
  {
    base: "/images/tejas/tejas-formation",
    alt: "HAL Tejas aircraft flying in formation",
  },
  {
    base: "/images/sulur/sulur-flight-line",
    alt: "HAL Tejas flight line at Air Force Station Sulur",
  },
  {
    base: "/images/sulur/sulur-pilots",
    alt: "Indian Air Force pilots and ground crew at Air Force Station Sulur",
  },
];

export function LoginScreen({
  onLoginSuccess,
  colorMode = "dark",
  onToggleColorMode,
  redirectNotice,
}: LoginScreenProps) {
  const [serviceNo, setServiceNo] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [activePhotoIndex, setActivePhotoIndex] = useState(0);

  useEffect(() => {
    if (
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      return;
    }
    const timer = window.setInterval(() => {
      setActivePhotoIndex((prev) => (prev + 1) % LOGIN_HERO_PHOTOS.length);
    }, 5000);
    return () => window.clearInterval(timer);
  }, []);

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
    <div style={{ minHeight: "100vh", display: "flex", flexDirection: "column" }}>
      <TricolourWipe />
      <div className="iaf-tricolour-hairline" aria-hidden="true" />

      <div className="iaf-hero-shell iaf-film-grain" style={{ flex: "1 0 auto" }}>
        {LOGIN_HERO_PHOTOS.map((photo, idx) => (
          <img
            key={photo.base}
            src={`${photo.base}-1024.webp`}
            srcSet={`${photo.base}-640.webp 640w, ${photo.base}-1024.webp 1024w, ${photo.base}-1600.webp 1600w`}
            sizes="100vw"
            alt={photo.alt}
            loading={idx === 0 ? "eager" : "lazy"}
            className="iaf-hero-photo"
            style={{
              opacity: idx === activePhotoIndex ? 0.78 : 0,
              transition: "opacity 900ms cubic-bezier(0.22, 1, 0.36, 1)",
            }}
          />
        ))}
        <div className="iaf-hero-scrim" aria-hidden="true" />

        <Center
          padding={6}
          minHeight="86vh"
          role="main"
          style={{ position: "relative", zIndex: 3 }}
        >
          <div
            style={{
              width: "100%",
              maxWidth: "1180px",
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
              gap: "2.5rem",
              alignItems: "center",
            }}
          >
            {/* Left: Editorial IAF Hero Copy */}
            <Reveal>
              <div className="iaf-hero-copy">
              <VStack gap={3} hAlign="start">
                <HStack gap={2} vAlign="center" wrap="wrap">
                  <img
                    src="/images/iaf/iaf-crest.svg"
                    alt="Official Indian Air Force Crest"
                    style={{ width: 44, height: 44, objectFit: "contain" }}
                  />
                  <img
                    src="/images/iaf/iaf-roundel.svg"
                    alt="Indian Air Force Roundel"
                    style={{ width: 20, height: 20, objectFit: "contain" }}
                  />
                  <span className="iaf-hud-label">
                    43 WING • AFS SULUR • COIMBATORE
                  </span>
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

                <div
                  className="iaf-motto"
                  style={{ fontSize: "1.2rem", fontWeight: 600 }}
                >
                  नभः स्पृशं दीप्तम्
                </div>

                <Heading level={1}>Trident Access Management System</Heading>
                <Text type="supporting" color="secondary">
                  <span style={{ color: "var(--iaf-offwhite)" }}>
                    Unified Biometric, ANPR &amp; Visitor Command Console
                  </span>
                </Text>

                <div
                  className="iaf-hud-label"
                  style={{ marginTop: "0.5rem" }}
                >
                  AFS SULUR • NO. 18 &amp; NO. 45 SQUADRONS • 11°00′49″N 77°09′35″E
                </div>
              </VStack>
              </div>
            </Reveal>

            {/* Right: Existing Operator Sign-In Card (unchanged logic & fields) */}
            <Reveal delay={0.1}>
              <HudFrame caption="STATION AUTHENTICATION" coordinates="43 WG LAN">
                <Card padding={6} width="100%" elevation="med">
                  <VStack gap={4}>
                    <form onSubmit={(e) => void handleSubmit(e)}>
                      <VStack gap={3}>
                        <Heading level={3}>Station Operator Sign-In</Heading>
                        {redirectNotice && (
                          <Banner status="info" title={redirectNotice} collapsible={false} />
                        )}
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
              </HudFrame>
            </Reveal>
          </div>
        </Center>
      </div>

      <TejasHeritageStrip />
      <IafFooter />
    </div>
  );
}
