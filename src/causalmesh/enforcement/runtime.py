"""Assemble the layer from what is on disk: contract, accounts file, claim registry."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from causalmesh.enforcement.config import EnforcementConfig
from causalmesh.enforcement.core import Decision, EnforcementContext, EnforcementLayer, ToolCall


def build_context(
    root: Path,
    *,
    accounts_file: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[EnforcementContext, EnforcementLayer]:
    """Find the contract at or above `root` and build the context and layer it declares.

    Raises `ContractError`, `AccountError` or `EnforcementConfigError` on a
    broken file: the caller turns any of them into a refusal.
    """
    from causalmesh.accounts import AccountBook
    from causalmesh.policy import Contract

    env = dict(os.environ if environ is None else environ)
    contract = Contract.find(root)
    base = contract.source.parent if contract is not None and contract.source else root
    config = EnforcementConfig.from_dict(
        contract.enforcement if contract is not None else {}, base=base
    )
    if accounts_file is None and env.get("CAUSALMESH_ACCOUNTS_FILE"):
        accounts_file = Path(env["CAUSALMESH_ACCOUNTS_FILE"])
    accounts = (
        AccountBook.load(accounts_file) if accounts_file is not None else AccountBook.find(base)
    )
    registry = None
    if config.claims.database is not None and config.claims.database.exists():
        from causalmesh.claims import ClaimRegistry

        registry = ClaimRegistry(config.claims.database)
    remote = None
    if config.claims.url is not None:
        from causalmesh.claims.remote import RemoteClaimRegistry

        remote = RemoteClaimRegistry(
            config.claims.url, token=env.get("CAUSALMESH_CLAIMS_TOKEN", "")
        )
    context = EnforcementContext(
        root=config.boundary.root,
        config=config,
        contract=contract,
        accounts=accounts,
        registry=registry,
        remote_claims=remote,
        environ=env,
    )
    return context, EnforcementLayer.from_names(config.protocols)


def evaluate_call(call: ToolCall, context: EnforcementContext, layer: EnforcementLayer) -> Decision:
    return layer.evaluate(call, context)
