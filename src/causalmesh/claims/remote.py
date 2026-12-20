"""A claim registry on another machine, reached through `serve --claims-db` (backlog (i)).

Implements the part of `ClaimRegistry` the gate and the enforcement layer
call (`may_write`, `check`, `record_denial`, `close`), so `Gate(registry=...)`
works unchanged across machines. Times passed in are ignored: the server
judges expiry on its own clock, which is the point of one coordinator.

Fails closed. If the coordinator cannot be reached or answers with an
error, `may_write` refuses with the reason; a lease check that silently
passed when the network was down would enforce nothing.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from causalmesh.claims.registry import Claim, ClaimOutcome, ClaimStatus

DEFAULT_TIMEOUT_S = 10.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # noqa: D401
        return None  # never send the token to a host a redirect names


def _claim(data: dict[str, Any] | None) -> Claim | None:
    if not data:
        return None
    return Claim(
        claim_id=str(data["claim_id"]),
        path=str(data["path"]),
        agent_id=str(data["agent_id"]),
        run_id=str(data["run_id"]),
        issued_at_us=int(data["issued_at_us"]),
        expires_at_us=int(data["expires_at_us"]),
        renewed_at_us=data.get("renewed_at_us"),
        released_at_us=data.get("released_at_us"),
        status=ClaimStatus(data["status"]),
        renewals=int(data.get("renewals", 0)),
        fence=int(data.get("fence", 0)),
    )


class RemoteClaimRegistry:
    def __init__(self, url: str, *, token: str, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("the claims coordinator URL must be http(s)://host[:port]")
        if parts.username or parts.password:
            raise ValueError("put the token in CAUSALMESH_CLAIMS_TOKEN, not in the URL")
        if not token:
            raise ValueError("a token is required to reach the claims coordinator")
        self.base = url.rstrip("/") + "/v1/claims"
        self._token = token
        self._timeout = timeout_s
        self._opener = urllib.request.build_opener(_NoRedirect())

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - scheme checked in __init__
            self.base + path,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._token}"},
            method="POST",
        )
        with self._opener.open(request, timeout=self._timeout) as response:
            parsed = json.loads(response.read())
        if not isinstance(parsed, dict):
            raise ValueError("the coordinator did not answer with a JSON object")
        return parsed

    def may_write(
        self,
        *,
        path: str,
        agent_id: str,
        run_id: str = "",
        now_us: int = 0,
        fence: int | None = None,
        record_denial: bool = False,
    ) -> ClaimOutcome:
        body: dict[str, Any] = {"agent_id": agent_id, "path": path, "record_denial": record_denial}
        if fence is not None:
            body["fence"] = fence
        try:
            answer = self._post("/check", body)
        except (OSError, ValueError, urllib.error.HTTPError) as exc:
            return ClaimOutcome(
                False,
                None,
                f"the claims coordinator could not be asked ({type(exc).__name__}); refusing the "
                "write rather than assuming the path is free",
            )
        holder = _claim(answer.get("holder"))
        return ClaimOutcome(
            bool(answer.get("granted")), None, str(answer.get("reason", "")), holder=holder
        )

    def record_denial(self, **_: Any) -> None:
        """Denials are recorded by the coordinator itself: ask with `may_write(record_denial=True)`."""

    def close(self) -> None:
        return None
