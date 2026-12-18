import jsQR from "jsqr";
import { createWorker } from "tesseract.js";
import type { ParsedOfflineVisitorDemographics } from "../api/types";

const AADHAAR_DIGIT_PATTERN =
  /(?<![A-Za-z0-9+\-])(?:\d{4}(?:[ -]\d{4}){2}|\d{12})(?![A-Za-z0-9-])/g;
const TAGGED_ID_PATTERN =
  /(?:aadhaar|aadhar|uidai|vid|rrn|my[-_ ]?number)\s*[:=\-]?\s*[\d -]{4,}/gi;

const OCR_NOISE_LINES = [
  /government\s+of\s+india/i,
  /unique\s+identification/i,
  /aadhaar/i,
  /mera\s+aadhaar/i,
  /help@uidai/i,
  /www\.uidai/i,
  /income\s+tax/i,
  /election\s+commission/i,
  /driving\s+licen[cs]e/i,
  /date\s+of\s+birth/i,
  /year\s+of\s+birth/i,
  /\bdob\b/i,
  /\byob\b/i,
  /\bmale\b|\bfemale\b|\btransgender\b/i,
  /address/i,
  /\[aadhaar\s+redacted\]/i,
];

/**
 * Strip 12-digit Aadhaar/UID numbers and tagged national ID tokens in-browser
 * before any extracted OCR text reaches UI state or backend payloads (DPDP-23).
 */
export function redactNationalIds(rawText: string): string {
  return rawText
    .replace(AADHAAR_DIGIT_PATTERN, "[Aadhaar Redacted]")
    .replace(TAGGED_ID_PATTERN, "[Aadhaar Redacted]");
}

function cleanCandidateNameLine(line: string): string | null {
  const cleaned = line
    .replace(/\[Aadhaar Redacted\]/gi, " ")
    .replace(/[^A-Za-z.\s-]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (cleaned.length < 3) return null;
  if (OCR_NOISE_LINES.some((pat) => pat.test(cleaned))) return null;
  const words = cleaned.split(" ").filter((w) => w.length >= 2);
  if (words.length < 1) return null;
  // Filter single-letter OCR garbage
  if (words.join("").length < 3) return null;
  return words.join(" ");
}

function extractAddressBlock(redactedLines: string[]): string | null {
  const addrIdx = redactedLines.findIndex((line) =>
    /^(?:address|addr)\s*[:\-]?/i.test(line)
  );
  const relationIdx = redactedLines.findIndex((line) =>
    /(?:^|\b)(?:S\/O|D\/O|W\/O|C\/O)\s*[:\-]?/i.test(line)
  );
  const startIdx = addrIdx >= 0 ? addrIdx : relationIdx;
  if (startIdx >= 0) {
    const collected: string[] = [];
    for (let idx = startIdx; idx < Math.min(redactedLines.length, startIdx + 5); idx += 1) {
      const rawLine = redactedLines[idx];
      if (!rawLine) continue;
      const line = rawLine
        .replace(/^(?:address|addr)\s*[:\-]?\s*/i, "")
        .replace(/\[Aadhaar Redacted\]/gi, "")
        .trim();
      if (!line) continue;
      if (/^pin\b|^mobile\b|^phone\b/i.test(line) && !/\d{6}/.test(line)) break;
      collected.push(line);
      if (/\b\d{6}\b/.test(line)) break;
    }
    const merged = collected
      .join(", ")
      .replace(/\s*,\s*,+/g, ", ")
      .replace(/^,\s*|,\s*$/g, "")
      .trim();
    return merged || null;
  }

  // Fallback: look for a line containing a 6-digit Indian PIN code
  const pinIdx = redactedLines.findIndex((line) => /\b\d{6}\b/.test(line));
  if (pinIdx >= 0) {
    const slice = redactedLines
      .slice(Math.max(0, pinIdx - 2), pinIdx + 1)
      .map((l) => l.replace(/\[Aadhaar Redacted\]/gi, "").trim())
      .filter(Boolean);
    const merged = slice.join(", ").replace(/\s*,\s*,+/g, ", ").trim();
    return merged || null;
  }
  return null;
}

/**
 * Extract DPDP-23-safe demographic fields from offline OCR text recognized from
 * an Aadhaar, Driving License, or Govt ID card image.
 */
export function extractDemographicsFromOcrText(
  rawText: string
): ParsedOfflineVisitorDemographics {
  const redacted = redactNationalIds(rawText);
  const lines = redacted
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);

  const dobMatch = redacted.match(
    /(?:DOB|D\.O\.B|Date\s+of\s+Birth|Year\s+of\s+Birth|YOB)\s*[:\-]?\s*(?:\d{1,2}[\/.\-]\d{1,2}[\/.\-])?((?:19|20)\d{2})/i
  );
  const yearOfBirth =
    dobMatch && dobMatch[1] ? Number.parseInt(dobMatch[1], 10) : null;

  let gender: string | null = null;
  if (/\bFEMALE\b/i.test(redacted)) {
    gender = "F";
  } else if (/\bMALE\b/i.test(redacted)) {
    gender = "M";
  } else if (/\bTRANSGENDER\b/i.test(redacted)) {
    gender = "O";
  }

  let fullName = "";
  const explicitNameMatch = redacted.match(
    /(?:^|\n)\s*Name\s*[:\-]\s*([A-Za-z][A-Za-z.\s-]{2,60})/i
  );
  if (explicitNameMatch && explicitNameMatch[1]) {
    fullName = cleanCandidateNameLine(explicitNameMatch[1]) ?? "";
  }

  if (!fullName) {
    const dobLineIdx = lines.findIndex((line) =>
      /(?:DOB|D\.O\.B|Date\s+of\s+Birth|Year\s+of\s+Birth|YOB)/i.test(line)
    );
    if (dobLineIdx > 0) {
      for (let i = dobLineIdx - 1; i >= Math.max(0, dobLineIdx - 3); i -= 1) {
        const lineText = lines[i];
        if (!lineText) continue;
        const candidate = cleanCandidateNameLine(lineText);
        if (candidate) {
          fullName = candidate;
          break;
        }
      }
    }
  }

  if (!fullName) {
    for (const line of lines) {
      if (/(?:^|\b)(?:S\/O|D\/O|W\/O|C\/O|Address)\b/i.test(line)) break;
      const candidate = cleanCandidateNameLine(line);
      if (candidate && candidate.split(" ").length >= 1) {
        fullName = candidate;
        break;
      }
    }
  }

  const localityCityState = extractAddressBlock(lines);
  if (!fullName && !localityCityState && yearOfBirth === null) {
    throw new Error(
      "Could not read clear English card text from that image. Hold the card closer in good light or try QR mode."
    );
  }

  return {
    full_name: fullName || "Verify Card Name",
    year_of_birth: yearOfBirth,
    gender,
    locality_city_state: localityCityState,
    embedded_photo_b64: null,
    id_redaction_marker: "[Aadhaar Redacted]",
    verified_offline_qr: false,
  };
}

/**
 * Synchronously scan an HTMLCanvasElement for a QR payload using bundled jsQR.
 */
export function decodeQrFromCanvas(canvas: HTMLCanvasElement): string | null {
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  if (!ctx || canvas.width === 0 || canvas.height === 0) {
    return null;
  }
  const imageData = ctx.getImageData(0, 0, canvas.width, canvas.height);
  const code = jsQR(imageData.data, imageData.width, imageData.height, {
    inversionAttempts: "attemptBoth",
  });
  return code?.data?.trim() || null;
}

/**
 * Run 100% offline English Tesseract OCR using bundled /tesseract/ WASM & traineddata.
 */
export async function runOfflineOcrOnCanvas(
  canvas: HTMLCanvasElement
): Promise<string> {
  const worker = await createWorker("eng", 1, {
    workerPath: "/tesseract/worker.min.js",
    corePath: "/tesseract",
    langPath: "/tesseract",
    gzip: true,
    cacheMethod: "none",
  });
  try {
    const result = await worker.recognize(canvas);
    return result.data.text ?? "";
  } finally {
    await worker.terminate();
  }
}

export async function renderDataUrlToCanvas(
  dataUrl: string
): Promise<HTMLCanvasElement> {
  const img = await new Promise<HTMLImageElement>((resolve, reject) => {
    const el = new Image();
    el.onload = () => resolve(el);
    el.onerror = () => reject(new Error("Could not decode image data"));
    el.src = dataUrl;
  });
  const maxDim = 1600;
  const scale = Math.min(1, maxDim / Math.max(img.width || 1, img.height || 1));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(img.width * scale));
  canvas.height = Math.max(1, Math.round(img.height * scale));
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    throw new Error("Canvas rendering unavailable in this browser");
  }
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  return canvas;
}

export async function renderFileToCanvas(file: File): Promise<HTMLCanvasElement> {
  const objectUrl = URL.createObjectURL(file);
  try {
    return await renderDataUrlToCanvas(objectUrl);
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}
