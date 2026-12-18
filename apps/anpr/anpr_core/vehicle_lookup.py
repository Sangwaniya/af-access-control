"""Non-blocking vehicle registry API client, single-call transaction cache, and compliance summary."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote

from anpr_core.config import VehicleLookupConfig

LOGGER = logging.getLogger(__name__)

_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any] | None]] = {}
_PRESENCE_CACHE: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}


def clear_lookup_cache() -> None:
    """Clear both GET lookup TTL cache and IN/OUT presence transaction cache."""
    with _CACHE_LOCK:
        _CACHE.clear()
        _PRESENCE_CACHE.clear()


def _resolve_auth_token(cfg: VehicleLookupConfig) -> str | None:
    if cfg.auth_token is not None:
        tok = cfg.auth_token.get_secret_value().strip()
        if tok:
            return tok
    env_tok = os.environ.get("ANPR_SERVER_TOKEN") or os.environ.get("AFS_EDGE_EDGE_NODE_TOKEN") or ""
    cleaned = env_tok.strip()
    return cleaned or None


def lookup_vehicle(plate: str, cfg: VehicleLookupConfig) -> dict[str, Any] | None:
    """Query GET {base_url}/{plate} with short timeout and TTL cache; fail-safe on errors."""
    clean = str(plate or "").strip().upper()
    if not clean or not cfg.enabled:
        return None

    key = (clean, cfg.base_url.rstrip("/"))
    now = time.monotonic()
    if cfg.cache_ttl_sec > 0:
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
            if cached is not None and cached[0] > now:
                return cached[1]

    url = f"{cfg.base_url.rstrip('/')}/{quote(clean, safe='')}"
    headers = {"Accept": "application/json"}
    token = _resolve_auth_token(cfg)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    result: dict[str, Any] | None = None
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(url, headers=headers, method="GET")
        with opener.open(req, timeout=cfg.timeout_sec) as resp:
            if resp.status == 200:
                parsed = json.loads(resp.read().decode("utf-8"))
                if isinstance(parsed, dict):
                    result = parsed
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            result = {"_not_found": True}
        else:
            LOGGER.debug("Vehicle lookup HTTP %s for %s", exc.code, clean)
    except Exception as exc:
        LOGGER.debug("Vehicle lookup unavailable for %s: %s", clean, exc)

    if cfg.cache_ttl_sec > 0:
        with _CACHE_LOCK:
            _CACHE[key] = (now + cfg.cache_ttl_sec, result)
    return result


def summarize_vehicle_record(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize owner, vehicle, permit, movement, and certificate details from either API schema."""
    if raw.get("_not_found"):
        return {
            "found": False,
            "is_registered": False,
            "persisted": False,
            "alert_tier": "RED",
            "primary_reason": "UNREGISTERED_VEHICLE",
            "sentry_halt_required": True,
            "certificates": [],
        }

    # Support both AnprGateDecisionResponse (vehicle_details nested) and flat VehicleDetailResponse.
    vd_raw = raw.get("vehicle_details")
    details: dict[str, Any] = vd_raw if isinstance(vd_raw, dict) else raw
    is_registered = bool(raw.get("is_registered", True))
    if "vehicle_details" in raw and raw.get("vehicle_details") is None and not is_registered:
        comp_unreg = raw.get("compliance_report")
        comp_u: dict[str, Any] = comp_unreg if isinstance(comp_unreg, dict) else {}
        return {
            "found": False,
            "is_registered": False,
            "persisted": bool(raw.get("persisted", False)),
            "movement_decision": str(raw.get("movement_decision") or "DENIED_GATE_UNAUTHORIZED"),
            "resulting_presence": raw.get("resulting_presence"),
            "direction_requested": str(raw.get("direction_requested") or "AUTO"),
            "alert_tier": str(raw.get("alert_tier") or comp_u.get("alert_tier") or "RED"),
            "primary_reason": str(
                raw.get("primary_reason") or comp_u.get("primary_reason") or "UNREGISTERED_VEHICLE"
            ),
            "sentry_halt_required": bool(raw.get("sentry_halt_required", True)),
            "certificates": [],
        }

    comp_raw = raw.get("compliance_report")
    comp: dict[str, Any] = comp_raw if isinstance(comp_raw, dict) else {}
    certs_field = comp.get("certificate_statuses")
    certs_raw: list[Any] = certs_field if isinstance(certs_field, list) else []
    certs: list[dict[str, Any]] = []
    for c in certs_raw:
        if not isinstance(c, dict):
            continue
        raw_tier = str(c.get("tier", "GREEN")).upper()
        norm_tier = "YELLOW" if raw_tier == "AMBER" else raw_tier
        certs.append(
            {
                "doc_kind": str(c.get("doc_kind", "")),
                "document_number": str(c.get("document_number") or ""),
                "expiry_date": str(c.get("expiry_date") or ""),
                "days_remaining": c.get("days_remaining"),
                "tier": norm_tier,
                "is_exempt": bool(c.get("is_exempt", False)),
            }
        )

    rank = str(details.get("owner_rank_or_title") or "").strip()
    name = str(details.get("owner_full_name") or "").strip()
    owner_display = f"{rank} {name}".strip()
    color = str(details.get("color") or "").strip()
    make_model = str(details.get("make_model") or "").strip()
    vehicle_desc = f"{color} {make_model}".strip()
    raw_alert = str(raw.get("alert_tier") or comp.get("alert_tier") or "").upper()
    norm_alert = "YELLOW" if raw_alert == "AMBER" else raw_alert

    banner_raw = raw.get("led_banner")
    banner: dict[str, Any] = banner_raw if isinstance(banner_raw, dict) else {}

    return {
        "found": True,
        "is_registered": True,
        "persisted": bool(raw.get("persisted", True)),
        "log_id": str(raw.get("log_id")) if raw.get("log_id") else None,
        "owner": owner_display,
        "service_no": str(details.get("owner_service_or_emp_no") or ""),
        "owner_pass_code": str(details.get("owner_display_pass_code") or ""),
        "vehicle_pass_code": str(details.get("vehicle_pass_code") or ""),
        "station_permit_no": str(details.get("station_permit_no") or ""),
        "permit_valid_from": str(details.get("permit_valid_from") or ""),
        "permit_valid_until": str(details.get("permit_valid_until") or ""),
        "rc_number": str(details.get("rc_number") or ""),
        "rc_expiry": str(details.get("rc_expiry") or ""),
        "dl_number": str(details.get("dl_number") or ""),
        "dl_holder_name": str(details.get("dl_holder_name") or ""),
        "dl_expiry": str(details.get("dl_expiry") or ""),
        "insurance_policy_no": str(details.get("insurance_policy_no") or ""),
        "insurance_provider": str(details.get("insurance_provider") or ""),
        "insurance_expiry": str(details.get("insurance_expiry") or ""),
        "puc_number": str(details.get("puc_number") or ""),
        "puc_expiry": str(details.get("puc_expiry") or ""),
        "vehicle_desc": vehicle_desc,
        "vehicle_category": str(details.get("vehicle_category") or ""),
        "status": str(details.get("status") or ""),
        "status_reason": str(details.get("status_reason") or ""),
        "owner_status": str(details.get("owner_status") or ""),
        "presence_state": str(raw.get("resulting_presence") or details.get("presence_state") or ""),
        "movement_decision": str(raw.get("movement_decision") or ""),
        "direction_requested": str(raw.get("direction_requested") or ""),
        "is_blacklisted": bool(details.get("is_blacklisted", False)),
        "blacklist_reason": str(details.get("blacklist_reason") or ""),
        "alert_tier": norm_alert,
        "primary_reason": str(raw.get("primary_reason") or comp.get("primary_reason") or ""),
        "headline_banner": str(banner.get("headline_banner") or ""),
        "sentry_halt_required": bool(
            raw.get("sentry_halt_required", comp.get("sentry_halt_required", False))
        ),
        "ba_check_prompt_required": bool(raw.get("ba_check_prompt_required", False)),
        "certificates": certs,
    }


def submit_anpr_event(
    plate: str,
    cfg: VehicleLookupConfig,
    *,
    gate_id: str | None = None,
    camera_id: str | None = None,
    direction: str | None = None,
    lane_type: str = "FOUR_WHEELER",
    ocr_confidence: float = 1.0,
    force_refresh: bool = False,
) -> tuple[dict[str, Any] | None, bool]:
    """Post a single ANPR IN/OUT scan to server (or fallback GET) with local presence cache.

    Returns ``(summarized_vehicle_info, served_from_cache)``. Repeated detections of the same
    ``(gate_id, camera_id, direction, plate)`` inside ``cfg.presence_cache_sec`` return cached
    data immediately without contacting the server again.
    """
    clean = str(plate or "").strip().upper()
    if not clean or not cfg.enabled:
        return None, False

    eff_gate = (gate_id or cfg.gate_id or "G2_MAIN").strip().upper()
    eff_cam = (camera_id or "").strip()
    eff_dir = (direction or cfg.direction or "AUTO").strip().upper()
    if eff_dir not in {"IN", "OUT", "AUTO"}:
        eff_dir = "AUTO"

    cache_key = (eff_gate, eff_cam, eff_dir, clean)
    now = time.monotonic()
    if not force_refresh and cfg.presence_cache_sec > 0:
        with _CACHE_LOCK:
            cached = _PRESENCE_CACHE.get(cache_key)
            if cached is not None and cached[0] > now:
                return dict(cached[1]), True

    summary: dict[str, Any] | None = None
    ttl_sec = cfg.presence_cache_sec

    if cfg.mode == "anpr_event" and cfg.event_url:
        req_body = json.dumps(
            {
                "raw_plate_text": clean,
                "gate_id": eff_gate,
                "lane_type": lane_type,
                "camera_id": eff_cam or None,
                "direction": eff_dir,
                "ocr_confidence": round(max(0.0, min(1.0, float(ocr_confidence))), 4),
                "duplicate_cooldown_sec": int(max(0, round(cfg.presence_cache_sec))),
                "save_only_if_valid": bool(cfg.save_only_if_valid),
                "source_mode": "EDGE_ANPR_GPU",
            },
            separators=(",", ":"),
        ).encode("utf-8")
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        token = _resolve_auth_token(cfg)
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(cfg.event_url, data=req_body, headers=headers, method="POST")
            with opener.open(req, timeout=cfg.timeout_sec) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
                if isinstance(parsed, dict):
                    summary = summarize_vehicle_record(parsed)
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            if exc.code == 422:
                summary = {
                    "found": False,
                    "is_registered": False,
                    "persisted": False,
                    "alert_tier": "RED",
                    "primary_reason": "INVALID_PLATE_FORMAT",
                    "movement_decision": "DENIED_GATE_UNAUTHORIZED",
                    "sentry_halt_required": True,
                    "certificates": [],
                }
            else:
                LOGGER.warning("ANPR event POST HTTP %s for %s: %s", exc.code, clean, err_body[:200])
                summary = {
                    "found": False,
                    "api_unavailable": True,
                    "alert_tier": "YELLOW",
                    "primary_reason": f"SERVER_HTTP_{exc.code}",
                    "certificates": [],
                }
                ttl_sec = min(5.0, max(1.0, cfg.presence_cache_sec))
        except Exception as exc:
            LOGGER.warning("ANPR event POST failed for %s: %s", clean, exc)
            summary = {
                "found": False,
                "api_unavailable": True,
                "alert_tier": "YELLOW",
                "primary_reason": "SERVER_UNREACHABLE",
                "certificates": [],
            }
            ttl_sec = min(5.0, max(1.0, cfg.presence_cache_sec))
    else:
        raw_v = lookup_vehicle(clean, cfg)
        if raw_v is not None:
            summary = summarize_vehicle_record(raw_v)

    if summary is not None and ttl_sec > 0:
        with _CACHE_LOCK:
            _PRESENCE_CACHE[cache_key] = (now + ttl_sec, dict(summary))
    return summary, False


def apply_vehicle_info_to_event(event: dict[str, Any], v_info: dict[str, Any]) -> None:
    """Attach summarized vehicle/compliance status fields onto a display event dictionary."""
    event["vehicle_info"] = v_info
    if v_info.get("movement_decision"):
        event["movement_decision"] = v_info["movement_decision"]
    if v_info.get("resulting_presence"):
        event["resulting_presence"] = v_info["resulting_presence"]
    if "persisted" in v_info:
        event["persisted"] = bool(v_info["persisted"])
    if "is_registered" in v_info:
        event["is_registered"] = bool(v_info["is_registered"])

    if event.get("list_status") == "blocked":
        return

    if v_info.get("found"):
        tier = str(v_info.get("alert_tier", "")).upper()
        if (
            v_info.get("is_blacklisted")
            or v_info.get("sentry_halt_required")
            or tier == "RED"
            or str(v_info.get("status", "")).upper() != "ACTIVE"
        ):
            event["list_status"] = "blocked"
            event["label"] = str(
                v_info.get("blacklist_reason") or v_info.get("primary_reason") or "SENTRY HALT"
            )
        elif tier in {"YELLOW", "AMBER"}:
            event["list_status"] = "warning"
            event["label"] = f"EXPIRING: {v_info.get('primary_reason') or 'YELLOW'}"
        elif tier == "GREEN":
            event["list_status"] = "allowed"
            event["label"] = str(v_info.get("primary_reason") or "COMPLIANT")
    elif not v_info.get("api_unavailable"):
        event["list_status"] = "blocked" if str(v_info.get("alert_tier", "")).upper() == "RED" else "unknown"
        event["label"] = str(v_info.get("primary_reason") or "UNREGISTERED / INVALID")


def get_cached_vehicle_summary(
    plate: str,
    cfg: VehicleLookupConfig,
    *,
    gate_id: str | None = None,
    camera_id: str | None = None,
    direction: str | None = None,
) -> dict[str, Any] | None:
    """Read cached vehicle summary in memory without performing any network request."""
    clean = str(plate or "").strip().upper()
    if not clean:
        return None
    eff_gate = (gate_id or cfg.gate_id or "G2_MAIN").strip().upper()
    eff_cam = (camera_id or "").strip()
    eff_dir = (direction or cfg.direction or "AUTO").strip().upper()
    if eff_dir not in {"IN", "OUT", "AUTO"}:
        eff_dir = "AUTO"
    key = (eff_gate, eff_cam, eff_dir, clean)
    with _CACHE_LOCK:
        cached = _PRESENCE_CACHE.get(key)
        if cached is not None:
            return dict(cached[1])
    return None


def enrich_event_with_backend(
    payload: dict[str, Any],
    cfg: VehicleLookupConfig,
) -> tuple[dict[str, Any], bool]:
    """Run single backend transaction/lookup on event creation so broadcast never repeats it."""
    out = dict(payload)
    plate = str(out.get("plate") or out.get("raw_text") or "").strip().upper()
    if not plate or not cfg.enabled or "vehicle_info" in out:
        return out, False

    v_info, from_cache = submit_anpr_event(
        plate,
        cfg,
        gate_id=str(out.get("gate_id") or cfg.gate_id),
        camera_id=str(out.get("camera_id") or ""),
        direction=str(out.get("direction") or cfg.direction),
        lane_type=str(out.get("lane_type") or "FOUR_WHEELER"),
        ocr_confidence=float(out.get("confidence", 1.0) or 1.0),
    )
    out["backend_from_cache"] = from_cache
    if v_info is not None:
        apply_vehicle_info_to_event(out, v_info)
    return out, from_cache
