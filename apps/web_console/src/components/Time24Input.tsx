import type { ComponentProps } from "react";
import { TimeInput, type ISOTimeString } from "@astryxdesign/core/TimeInput";
import { toIsoTimeString } from "../utils/humanLabels";

export interface Time24InputProps {
  label: string;
  value?: string | null;
  onChange: (value: ISOTimeString | undefined) => void;
  fallback?: string;
  hourFormat?: "24h" | "12h";
  presentation?: ComponentProps<typeof TimeInput>["presentation"];
  hasClear?: boolean;
  isRequired?: boolean;
  isOptional?: boolean;
  isDisabled?: boolean;
  isLabelHidden?: boolean;
  description?: string;
  placeholder?: string;
  size?: ComponentProps<typeof TimeInput>["size"];
  width?: ComponentProps<typeof TimeInput>["width"];
  status?: ComponentProps<typeof TimeInput>["status"];
  id?: string;
  htmlName?: string;
}

/** Strict 24-hour (HH:MM) time field across Windows/Linux/macOS regardless of OS locale. */
export function Time24Input({
  label,
  value,
  onChange,
  fallback,
  hasClear = false,
  isRequired = false,
  isOptional = false,
  isDisabled = false,
  isLabelHidden = false,
  description,
  placeholder = "HH:MM (24h)",
  size = "md",
  width,
  status,
  id,
}: Time24InputProps) {
  const resolvedValue: ISOTimeString | undefined = value
    ? toIsoTimeString(value, fallback ?? "00:00")
    : fallback
      ? toIsoTimeString(fallback, "00:00")
      : undefined;

  return (
    <TimeInput
      id={id}
      label={label}
      value={resolvedValue}
      onChange={(nextVal) => {
        if (!nextVal) {
          onChange(undefined);
          return;
        }
        onChange(toIsoTimeString(String(nextVal).slice(0, 5), fallback ?? "00:00"));
      }}
      hourFormat="24h"
      presentation="text-input"
      placeholder={placeholder}
      hasClear={hasClear}
      isRequired={isRequired}
      isOptional={isOptional}
      isDisabled={isDisabled}
      isLabelHidden={isLabelHidden}
      description={description}
      size={size}
      width={width}
      status={status}
    />
  );
}
