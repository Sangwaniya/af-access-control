"""Security primitives for afs-sulur: AES-256-GCM vault, Argon2id RBAC, and approver stamps."""

from core_server.security.approver_stamp import (
    ApproverBiometricError,
    ApproverTicketManager,
    TicketReplayError,
    TicketValidationError,
)
from core_server.security.auth_rbac import (
    AuthenticationError,
    KioskDisplayPrincipal,
    KioskGateMismatchError,
    OperatorPrincipal,
    TokenService,
    WorkstationNodePrincipal,
    get_current_principal,
    hash_password,
    require_edge_node,
    require_gate_wall_viewer,
    require_roles,
    verify_password,
)
from core_server.security.crypto_vault import (
    CryptoVault,
    VaultConfigurationError,
    VaultIntegrityError,
)
from core_server.security.qr_slip_signer import (
    InvalidQrSlipError,
    QrSlipClaims,
    QrSlipSigner,
)

__all__ = [
    "ApproverBiometricError",
    "ApproverTicketManager",
    "AuthenticationError",
    "CryptoVault",
    "InvalidQrSlipError",
    "KioskDisplayPrincipal",
    "KioskGateMismatchError",
    "OperatorPrincipal",
    "QrSlipClaims",
    "QrSlipSigner",
    "TicketReplayError",
    "TicketValidationError",
    "TokenService",
    "VaultConfigurationError",
    "VaultIntegrityError",
    "WorkstationNodePrincipal",
    "get_current_principal",
    "hash_password",
    "require_edge_node",
    "require_gate_wall_viewer",
    "require_roles",
    "verify_password",
]
