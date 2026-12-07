import { Banner } from "@astryxdesign/core/Banner";
import { ApiError } from "../api/client";
import { translateErrorMessage } from "../utils/humanLabels";

interface FeedbackBannerProps {
  statusMsg?: string | null;
  errorMsg?: string | null;
  warningMsg?: string | null;
  onDismissStatus?: () => void;
  onDismissError?: () => void;
  onDismissWarning?: () => void;
}

export function formatOperatorError(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    return translateErrorMessage(err.status, err.detail);
  }
  if (err instanceof Error && err.message.trim()) {
    return err.message;
  }
  return fallback;
}

export function FeedbackBanner({
  statusMsg,
  errorMsg,
  warningMsg,
  onDismissStatus,
  onDismissError,
  onDismissWarning,
}: FeedbackBannerProps) {
  if (!statusMsg && !errorMsg && !warningMsg) {
    return null;
  }

  return (
    <>
      {errorMsg && (
        <Banner
          status="error"
          title="Action Blocked / Verification Required"
          description={errorMsg}
          collapsible={false}
          isDismissable={Boolean(onDismissError)}
          onDismiss={onDismissError}
        />
      )}
      {warningMsg && (
        <Banner
          status="warning"
          title="Operational Advisory"
          description={warningMsg}
          collapsible={false}
          isDismissable={Boolean(onDismissWarning)}
          onDismiss={onDismissWarning}
        />
      )}
      {statusMsg && (
        <Banner
          status="success"
          title={statusMsg}
          collapsible={false}
          isDismissable={Boolean(onDismissStatus)}
          onDismiss={onDismissStatus}
        />
      )}
    </>
  );
}
