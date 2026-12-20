"""The `enforcement:` section of `causalmesh.yaml`.

```yaml
enforcement:
  protocols: [account-boundary, execution-boundary, contract]   # the default
  boundary:
    root: .                 # writes stay under here (relative to causalmesh.yaml)
    writable: [/tmp]        # other places a write may go (default: the system temp dir)
    protected: [.env, "*.pem"]   # never read or written by an agent
    shell: gate             # gate | readonly | deny
    network: allow          # allow | deny  (curl, wget, ssh, ...)
    opaque: allow           # allow | deny  (python -c, bash -c, eval: writes cannot be seen)
    allow_dangerous: []     # e.g. [git-push-force]; sudo, rm -rf /, curl|sh ... otherwise refused
  claims:
    database: .causalmesh/claims.sqlite   # the shared lease registry; absent = no lease checks
    run_id: shared
    # url: https://coordinator:8420       # instead of database: leases on another machine

```

Every key is optional. An unknown key or value is an error, not a default.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_PROTECTED = (".env", ".env.local", "*.pem", ".causalmesh/keys/*")
SHELL_MODES = ("gate", "readonly", "deny")
DANGER_KINDS = (
    "privilege",
    "destroy-root",
    "disk",
    "pipe-to-shell",
    "world-writable",
    "git-push-force",
    "power",
    "fork-bomb",
)


class EnforcementConfigError(ValueError):
    pass


@dataclass(frozen=True)
class BoundaryConfig:
    root: Path
    writable: tuple[Path, ...] = (Path(tempfile.gettempdir()),)
    protected: tuple[str, ...] = DEFAULT_PROTECTED
    shell: str = "gate"
    network: str = "allow"
    opaque: str = "allow"
    allow_dangerous: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ClaimsConfig:
    database: Path | None = None
    run_id: str = "shared"
    # A coordinator (`serve --claims-db`) for agents on several machines.
    # Its token comes from CAUSALMESH_CLAIMS_TOKEN, never from the contract.
    url: str | None = None


@dataclass(frozen=True)
class EnforcementConfig:
    protocols: tuple[str, ...]
    boundary: BoundaryConfig
    claims: ClaimsConfig

    @classmethod
    def default(cls, base: Path) -> EnforcementConfig:
        return cls.from_dict({}, base=base)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any], *, base: Path) -> EnforcementConfig:
        from causalmesh.enforcement.core import BUILTIN_ORDER

        if not isinstance(raw, Mapping):
            raise EnforcementConfigError("`enforcement` must be a mapping")
        protocols = raw.get("protocols", list(BUILTIN_ORDER))
        if not isinstance(protocols, list) or not all(isinstance(p, str) for p in protocols):
            raise EnforcementConfigError("enforcement.protocols must be a list of names")
        if len(set(protocols)) != len(protocols):
            raise EnforcementConfigError("enforcement.protocols names a protocol twice")

        b = raw.get("boundary") or {}
        if not isinstance(b, Mapping):
            raise EnforcementConfigError("enforcement.boundary must be a mapping")
        known = {
            "root",
            "writable",
            "protected",
            "shell",
            "network",
            "opaque",
            "allow_dangerous",
        }
        unknown = set(b) - known
        if unknown:
            raise EnforcementConfigError(
                f"unknown key(s) in enforcement.boundary: {sorted(unknown)}"
            )

        def _path(value: object, where: str) -> Path:
            if not isinstance(value, str) or not value.strip():
                raise EnforcementConfigError(f"{where} must be a path")
            p = Path(value).expanduser()
            return p if p.is_absolute() else base / p

        def _choice(key: str, choices: tuple[str, ...], default: str) -> str:
            value = b.get(key, default)
            if value not in choices:
                raise EnforcementConfigError(
                    f"enforcement.boundary.{key} must be one of {list(choices)}, got {value!r}"
                )
            return str(value)

        writable_raw = b.get("writable", [tempfile.gettempdir()])
        protected_raw = b.get("protected", list(DEFAULT_PROTECTED))
        danger_raw = b.get("allow_dangerous", [])
        for key, value in (
            ("writable", writable_raw),
            ("protected", protected_raw),
            ("allow_dangerous", danger_raw),
        ):
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise EnforcementConfigError(
                    f"enforcement.boundary.{key} must be a list of strings"
                )
        bad = sorted(set(danger_raw) - set(DANGER_KINDS))
        if bad:
            raise EnforcementConfigError(
                f"enforcement.boundary.allow_dangerous: unknown kind(s) {bad}; known {list(DANGER_KINDS)}"
            )
        boundary = BoundaryConfig(
            root=_path(b.get("root", "."), "enforcement.boundary.root"),
            writable=tuple(_path(w, "enforcement.boundary.writable") for w in writable_raw),
            protected=tuple(protected_raw),
            shell=_choice("shell", SHELL_MODES, "gate"),
            network=_choice("network", ("allow", "deny"), "allow"),
            opaque=_choice("opaque", ("allow", "deny"), "allow"),
            allow_dangerous=frozenset(danger_raw),
        )

        c = raw.get("claims") or {}
        if not isinstance(c, Mapping):
            raise EnforcementConfigError("enforcement.claims must be a mapping")
        unknown = set(c) - {"database", "run_id", "url"}
        if unknown:
            raise EnforcementConfigError(f"unknown key(s) in enforcement.claims: {sorted(unknown)}")
        run_id = c.get("run_id", "shared")
        if not isinstance(run_id, str) or not run_id.strip():
            raise EnforcementConfigError("enforcement.claims.run_id must be a non-empty string")
        url = c.get("url")
        if url is not None and (
            not isinstance(url, str) or not url.startswith(("http://", "https://"))
        ):
            raise EnforcementConfigError("enforcement.claims.url must be an http(s) URL")
        if url and c.get("database"):
            raise EnforcementConfigError(
                "enforcement.claims names both a database and a url; one registry, one place"
            )
        claims = ClaimsConfig(
            url=url,
            database=_path(c["database"], "enforcement.claims.database")
            if c.get("database")
            else None,
            run_id=run_id,
        )
        return cls(protocols=tuple(protocols), boundary=boundary, claims=claims)
