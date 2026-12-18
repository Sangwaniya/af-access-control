"""Argon2id password verification, HMAC-SHA256 bearer sessions, and RBAC guards."""

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, ClassVar, Literal, cast
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from core_server.config import Settings
from shared_contracts.enums import SystemRole

_SIGNING_SCHEME = "afs1"
_KIOSK_SIGNING_SCHEME = "afsk1"
_EDGE_NODE_SIGNING_SCHEME = "afse1"
_PASSWORD_HASHER = PasswordHasher()
_BEARER_SCHEME = HTTPBearer(auto_error=False)


class AuthenticationError(ValueError):
    """Raised when an operator bearer credential is malformed, tampered, or expired."""


class KioskGateMismatchError(PermissionError):
    """Raised when a gate-locked WALL_KIOSK credential attempts to read another gate."""


class OperatorPrincipal(BaseModel):
    """Verified authenticated operator extracted from a signed bearer session."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    service_no: str
    rank: str
    full_name: str
    role: SystemRole
    can_approve_passes: bool
    jti: str
    issued_at: datetime
    expires_at: datetime


class KioskDisplayPrincipal(BaseModel):
    """Least-privilege gate-locked principal extracted from a WALL_KIOSK display token."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    token_kind: Literal["WALL_KIOSK"] = "WALL_KIOSK"  # noqa: S105
    gate_id: str
    workstation_label: str
    issued_by_operator_id: UUID
    issued_by_service_no: str
    jti: str
    issued_at: datetime
    expires_at: datetime


class WorkstationNodePrincipal(BaseModel):
    """Least-privilege workstation principal extracted from a signed EDGE_NODE token."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    token_kind: Literal["EDGE_NODE"] = Field(default="EDGE_NODE")
    node_id: UUID
    workstation_code: str
    assigned_gate_id: str
    is_hot_standby: bool
    jti: str = ""
    issued_at: datetime | None = None
    expires_at: datetime | None = None


def hash_password(password: str) -> str:
    """Hash an operator password using Argon2id."""
    if not password:
        raise ValueError("Password must not be empty")
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify an operator password against a stored Argon2id hash."""
    if not password or not password_hash:
        return False
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    try:
        return base64.urlsafe_b64decode(f"{encoded}{padding}".encode("ascii"))
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise AuthenticationError("Invalid base64url segment") from exc


class TokenService:
    """Issues and verifies compact HMAC-SHA256 signed operator session credentials."""

    def __init__(self, secret_key: str, default_ttl_min: int = 480) -> None:
        if len(secret_key) < 32:
            raise ValueError("Signing key material must be at least 32 characters")
        self._secret = secret_key.encode("utf-8")
        self._default_ttl_min = default_ttl_min

    @classmethod
    def from_settings(cls, settings: Settings) -> "TokenService":
        """Create TokenService configured from application Settings."""
        return cls(
            secret_key=settings.AUTH_TOKEN_SECRET,
            default_ttl_min=settings.OPERATOR_TOKEN_TTL_MIN,
        )

    def _sign_segment(self, signing_input: str) -> str:
        digest = hmac.new(self._secret, signing_input.encode("ascii"), hashlib.sha256).digest()
        return _b64u_encode(digest)

    def issue_operator_token(
        self,
        *,
        operator_id: UUID,
        service_no: str,
        rank: str,
        full_name: str,
        role: SystemRole,
        can_approve_passes: bool,
        ttl_min: int | None = None,
        now: datetime | None = None,
    ) -> tuple[str, datetime]:
        """Mint a signed session credential and return (bearer_string, expires_at_utc)."""
        issued_at = (now or datetime.now(UTC)).astimezone(UTC)
        ttl = self._default_ttl_min if ttl_min is None else ttl_min
        expires_at = issued_at + timedelta(minutes=ttl)

        claims: dict[str, Any] = {
            "token_kind": "OPERATOR",
            "sub": str(operator_id),
            "service_no": service_no,
            "rank": rank,
            "full_name": full_name,
            "role": role.value,
            "can_approve_passes": can_approve_passes,
            "iat": int(issued_at.timestamp()),
            "exp": int(expires_at.timestamp()),
            "jti": uuid4().hex,
        }
        canonical = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
        payload_b64 = _b64u_encode(canonical)
        signing_input = f"{_SIGNING_SCHEME}.{payload_b64}"
        signature_b64 = self._sign_segment(signing_input)
        return (f"{signing_input}.{signature_b64}", expires_at)

    def verify_operator_token(
        self,
        bearer_str: str,
        now: datetime | None = None,
    ) -> OperatorPrincipal:
        """Verify HMAC-SHA256 signature and expiry, returning OperatorPrincipal."""
        parts = bearer_str.split(".")
        if len(parts) != 3 or parts[0] != _SIGNING_SCHEME:
            raise AuthenticationError("Malformed operator bearer credential")

        scheme, payload_b64, signature_b64 = parts
        expected_sig = self._sign_segment(f"{scheme}.{payload_b64}")
        if not hmac.compare_digest(signature_b64, expected_sig):
            raise AuthenticationError("Operator credential signature verification failed")

        try:
            claims = json.loads(_b64u_decode(payload_b64).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AuthenticationError("Corrupted operator credential claims") from exc

        if not isinstance(claims, dict):
            raise AuthenticationError("Invalid operator claims structure")
        if claims.get("token_kind", "OPERATOR") != "OPERATOR":
            raise AuthenticationError("Credential token_kind is not valid for operator endpoints")

        try:
            iat_ts = int(claims["iat"])
            exp_ts = int(claims["exp"])
            operator_id = UUID(str(claims["sub"]))
            role = SystemRole(str(claims["role"]))
            service_no = str(claims["service_no"])
            rank = str(claims["rank"])
            full_name = str(claims["full_name"])
            can_approve_passes = bool(claims["can_approve_passes"])
            jti = str(claims["jti"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AuthenticationError("Incomplete or invalid operator claims") from exc

        current_ts = int((now or datetime.now(UTC)).astimezone(UTC).timestamp())
        if current_ts >= exp_ts:
            raise AuthenticationError("Operator credential expired")

        return OperatorPrincipal(
            id=operator_id,
            service_no=service_no,
            rank=rank,
            full_name=full_name,
            role=role,
            can_approve_passes=can_approve_passes,
            jti=jti,
            issued_at=datetime.fromtimestamp(iat_ts, tz=UTC),
            expires_at=datetime.fromtimestamp(exp_ts, tz=UTC),
        )

    def issue_kiosk_display_token(
        self,
        *,
        gate_id: str,
        workstation_label: str,
        issued_by_operator_id: UUID,
        issued_by_service_no: str,
        ttl_days: int = 30,
        now: datetime | None = None,
    ) -> tuple[str, datetime]:
        """Mint a domain-separated HMAC-SHA256 WALL_KIOSK token locked to one gate_id."""
        if ttl_days < 1 or ttl_days > 365:
            raise ValueError("ttl_days must be between 1 and 365")
        norm_gate = gate_id.strip().upper()
        norm_label = workstation_label.strip()
        if not norm_gate or not norm_label:
            raise ValueError("gate_id and workstation_label must not be blank")

        issued_at = (now or datetime.now(UTC)).astimezone(UTC)
        expires_at = issued_at + timedelta(days=ttl_days)
        claims: dict[str, Any] = {
            "token_kind": "WALL_KIOSK",
            "gate_id": norm_gate,
            "workstation_label": norm_label,
            "sub": str(issued_by_operator_id),
            "issued_by_service_no": issued_by_service_no,
            "iat": int(issued_at.timestamp()),
            "exp": int(expires_at.timestamp()),
            "jti": uuid4().hex,
        }
        canonical = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
        payload_b64 = _b64u_encode(canonical)
        signing_input = f"{_KIOSK_SIGNING_SCHEME}.{payload_b64}"
        signature_b64 = self._sign_segment(signing_input)
        return (f"{signing_input}.{signature_b64}", expires_at)

    def verify_kiosk_display_token(
        self,
        token_str: str,
        now: datetime | None = None,
    ) -> KioskDisplayPrincipal:
        """Verify HMAC-SHA256 signature, WALL_KIOSK domain claim, and expiry."""
        parts = token_str.split(".")
        if len(parts) != 3 or parts[0] != _KIOSK_SIGNING_SCHEME:
            raise AuthenticationError("Malformed kiosk display credential")

        scheme, payload_b64, signature_b64 = parts
        expected_sig = self._sign_segment(f"{scheme}.{payload_b64}")
        if not hmac.compare_digest(signature_b64, expected_sig):
            raise AuthenticationError("Kiosk display credential signature verification failed")

        try:
            claims = json.loads(_b64u_decode(payload_b64).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AuthenticationError("Corrupted kiosk display credential claims") from exc

        if not isinstance(claims, dict) or claims.get("token_kind") != "WALL_KIOSK":
            raise AuthenticationError("Invalid kiosk display token_kind claim")

        try:
            iat_ts = int(claims["iat"])
            exp_ts = int(claims["exp"])
            gate_id = str(claims["gate_id"]).strip().upper()
            workstation_label = str(claims["workstation_label"]).strip()
            issued_by_operator_id = UUID(str(claims["sub"]))
            issued_by_service_no = str(claims["issued_by_service_no"]).strip()
            jti = str(claims["jti"]).strip()
        except (KeyError, TypeError, ValueError) as exc:
            raise AuthenticationError("Incomplete or invalid kiosk display claims") from exc

        if not gate_id or not workstation_label or not issued_by_service_no or not jti:
            raise AuthenticationError("Blank required fields in kiosk display claims")

        current_ts = int((now or datetime.now(UTC)).astimezone(UTC).timestamp())
        if current_ts >= exp_ts:
            raise AuthenticationError("Kiosk display credential expired")

        return KioskDisplayPrincipal(
            gate_id=gate_id,
            workstation_label=workstation_label,
            issued_by_operator_id=issued_by_operator_id,
            issued_by_service_no=issued_by_service_no,
            jti=jti,
            issued_at=datetime.fromtimestamp(iat_ts, tz=UTC),
            expires_at=datetime.fromtimestamp(exp_ts, tz=UTC),
        )

    def verify_wall_viewer_token(
        self,
        token_str: str,
        *,
        gate_id: str,
        now: datetime | None = None,
    ) -> OperatorPrincipal | KioskDisplayPrincipal:
        """Verify either an OperatorPrincipal or a gate-matched KioskDisplayPrincipal."""
        normalized_gate = gate_id.strip().upper()
        if token_str.startswith(f"{_KIOSK_SIGNING_SCHEME}."):
            kiosk = self.verify_kiosk_display_token(token_str, now=now)
            if kiosk.gate_id != normalized_gate:
                raise KioskGateMismatchError(
                    f"Kiosk token for gate {kiosk.gate_id} is forbidden on gate {normalized_gate}"
                )
            return kiosk
        return self.verify_operator_token(token_str, now=now)

    def issue_edge_node_token(
        self,
        *,
        node_id: UUID,
        workstation_code: str,
        assigned_gate_id: str,
        is_hot_standby: bool,
        ttl_days: int = 365,
        now: datetime | None = None,
    ) -> tuple[str, datetime]:
        """Mint a domain-separated HMAC-SHA256 EDGE_NODE token for a workstation daemon."""
        if ttl_days < 1 or ttl_days > 1825:
            raise ValueError("ttl_days must be between 1 and 1825")
        norm_code = workstation_code.strip().upper()
        norm_gate = assigned_gate_id.strip().upper()
        if not norm_code or not norm_gate:
            raise ValueError("workstation_code and assigned_gate_id must not be blank")

        issued_at = (now or datetime.now(UTC)).astimezone(UTC)
        expires_at = issued_at + timedelta(days=ttl_days)
        claims: dict[str, Any] = {
            "token_kind": "EDGE_NODE",
            "sub": str(node_id),
            "workstation_code": norm_code,
            "assigned_gate_id": norm_gate,
            "is_hot_standby": bool(is_hot_standby),
            "iat": int(issued_at.timestamp()),
            "exp": int(expires_at.timestamp()),
            "jti": uuid4().hex,
        }
        canonical = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
        payload_b64 = _b64u_encode(canonical)
        signing_input = f"{_EDGE_NODE_SIGNING_SCHEME}.{payload_b64}"
        signature_b64 = self._sign_segment(signing_input)
        return (f"{signing_input}.{signature_b64}", expires_at)

    def verify_edge_node_token(
        self,
        token_str: str,
        now: datetime | None = None,
    ) -> WorkstationNodePrincipal:
        """Verify HMAC-SHA256 signature, EDGE_NODE domain claim, and expiry."""
        parts = token_str.split(".")
        if len(parts) != 3 or parts[0] != _EDGE_NODE_SIGNING_SCHEME:
            raise AuthenticationError("Malformed edge node credential")

        scheme, payload_b64, signature_b64 = parts
        expected_sig = self._sign_segment(f"{scheme}.{payload_b64}")
        if not hmac.compare_digest(signature_b64, expected_sig):
            raise AuthenticationError("Edge node credential signature verification failed")

        try:
            claims = json.loads(_b64u_decode(payload_b64).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AuthenticationError("Corrupted edge node credential claims") from exc

        if not isinstance(claims, dict) or claims.get("token_kind") != "EDGE_NODE":
            raise AuthenticationError("Invalid edge node token_kind claim")

        try:
            iat_ts = int(claims["iat"])
            exp_ts = int(claims["exp"])
            node_id = UUID(str(claims["sub"]))
            workstation_code = str(claims["workstation_code"]).strip().upper()
            assigned_gate_id = str(claims["assigned_gate_id"]).strip().upper()
            is_hot_standby = bool(claims["is_hot_standby"])
            jti = str(claims["jti"]).strip()
        except (KeyError, TypeError, ValueError) as exc:
            raise AuthenticationError("Incomplete or invalid edge node claims") from exc

        if not workstation_code or not assigned_gate_id or not jti:
            raise AuthenticationError("Blank required fields in edge node claims")

        current_ts = int((now or datetime.now(UTC)).astimezone(UTC).timestamp())
        if current_ts >= exp_ts:
            raise AuthenticationError("Edge node credential expired")

        return WorkstationNodePrincipal(
            node_id=node_id,
            workstation_code=workstation_code,
            assigned_gate_id=assigned_gate_id,
            is_hot_standby=is_hot_standby,
            jti=jti,
            issued_at=datetime.fromtimestamp(iat_ts, tz=UTC),
            expires_at=datetime.fromtimestamp(exp_ts, tz=UTC),
        )


def get_token_service(request: Request) -> TokenService:
    """Resolve TokenService from FastAPI application state."""
    return cast(TokenService, request.app.state.token_service)


def get_current_principal(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)],
    token_service: Annotated[TokenService, Depends(get_token_service)],
) -> OperatorPrincipal:
    """FastAPI dependency enforcing valid authenticated bearer credentials."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing operator bearer credential",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return token_service.verify_operator_token(credentials.credentials)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def require_roles(
    *allowed_roles: SystemRole,
) -> Callable[[OperatorPrincipal], OperatorPrincipal]:
    """Return a FastAPI dependency restricting access to specified SystemRole members."""
    allowed_set = frozenset(allowed_roles)

    def _role_guard(
        principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    ) -> OperatorPrincipal:
        if principal.role not in allowed_set:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role {principal.role.value} is not authorized for this operation",
            )
        return principal

    return _role_guard


def require_gate_wall_viewer(
    gate_id: str,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)],
    token_service: Annotated[TokenService, Depends(get_token_service)],
) -> OperatorPrincipal | KioskDisplayPrincipal:
    """FastAPI dependency allowing Operators or a gate-matched WALL_KIOSK display token."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer credential for gate wall access",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return token_service.verify_wall_viewer_token(
            credentials.credentials,
            gate_id=gate_id,
        )
    except KioskGateMismatchError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def require_edge_node(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)],
    token_service: Annotated[TokenService, Depends(get_token_service)],
) -> WorkstationNodePrincipal:
    """FastAPI dependency permitting only scoped EDGE_NODE workstation tokens."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing EDGE_NODE bearer credential",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return token_service.verify_edge_node_token(credentials.credentials)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def get_operator_or_edge_node(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)],
    token_service: Annotated[TokenService, Depends(get_token_service)],
) -> OperatorPrincipal | WorkstationNodePrincipal:
    """Allow authenticated station operators or valid EDGE_NODE workstation credentials."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer credential",
            headers={"WWW-Authenticate": "Bearer"},
        )
    raw = credentials.credentials
    try:
        if raw.startswith(f"{_EDGE_NODE_SIGNING_SCHEME}."):
            return token_service.verify_edge_node_token(raw)
        return token_service.verify_operator_token(raw)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def require_roles_or_edge_node(
    *allowed_roles: SystemRole,
) -> Callable[
    [OperatorPrincipal | WorkstationNodePrincipal],
    OperatorPrincipal | WorkstationNodePrincipal,
]:
    """Permit specified operator roles OR authenticated EDGE_NODE workstations."""
    allowed_set = frozenset(allowed_roles)

    def _guard(
        principal: Annotated[
            OperatorPrincipal | WorkstationNodePrincipal,
            Depends(get_operator_or_edge_node),
        ],
    ) -> OperatorPrincipal | WorkstationNodePrincipal:
        if isinstance(principal, OperatorPrincipal) and principal.role not in allowed_set:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role {principal.role.value} is not authorized for this operation",
            )
        return principal

    return _guard
