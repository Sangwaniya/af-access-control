"""Security primitives for afs-sulur: AES-256-GCM vault, Argon2id RBAC, and approver stamps."""

from core_server.security.approver_stamp import (
    ApproverBiometricError,
    ApproverTicketManager,
    TicketReplayError,
    TicketValidationError,
)
from core_server.security.auth_rbac import (
    AuthenticationError,
    OperatorPrincipal,
    TokenService,
    get_current_principal,
    hash_password,
    require_roles,
    verify_password,
)
from core_server.security.crypto_vault import (
    CryptoVault,
    VaultConfigurationError,
    VaultIntegrityError,
)

__all__ = [
    "ApproverBiometricError",
    "ApproverTicketManager",
    "AuthenticationError",
    "CryptoVault",
    "OperatorPrincipal",
    "TicketReplayError",
    "TicketValidationError",
    "TokenService",
    "VaultConfigurationError",
    "VaultIntegrityError",
    "get_current_principal",
    "hash_password",
    "require_roles",
    "verify_password",
]
