"""Verification of the OpenID Connect ``id_token`` from the consent round trip.

The token endpoint answers with an access token *and* an ``id_token``. The access
token is opaque to us; the ``id_token`` is the only statement Microsoft makes
about **which directory** the consenting account belongs to and **which request**
the answer belongs to. Until it is verified neither statement is worth anything.

Two layers, deliberately separate:

* :func:`verify_id_token` - the token itself: RS256 signature against Microsoft's
  published keys, audience (our client id), issuer (bound to the token's own
  ``tid``), expiry. Only the live adapter has a real token to verify, so it calls
  this.
* :func:`check_connection_claims` - what the claims mean for *this* connection:
  the ``nonce`` must be the one stored with the OAuth state, and the ``tid`` must
  be a tenant this installation accepts. The service calls this for every
  adapter, so the mock is held to the same policy as the live path.

Nothing here logs a claim value. Failures carry a stable code and nothing else.
"""

from __future__ import annotations

import re
import time
from typing import Any

import httpx
import jwt

from mailflow.core.config import Settings
from mailflow.core.security import constant_time_equals

#: The directory that holds personal Microsoft accounts. MailFlow targets work and
#: school accounts only (docs/microsoft-365/entra-app-setup.md, section 2).
PERSONAL_ACCOUNTS_TENANT_ID = "9188040d-6c67-4c5b-b112-36a304b66dad"

#: Authority segments that admit more than one directory.
MULTI_TENANT_HINTS = frozenset({"organizations", "common"})

#: The only claims kept after verification. Name, e-mail and object id stay out:
#: nothing downstream needs them and they are personal data.
KEPT_CLAIMS = ("iss", "aud", "tid", "nonce", "exp", "iat")

_GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

#: Clock skew tolerated on ``exp``/``iat``/``nbf``.
LEEWAY_SECONDS = 120
#: How long a fetched key set is trusted before it is fetched again.
JWKS_TTL_SECONDS = 3600


class IdTokenError(Exception):
    """The ``id_token`` was missing, unverifiable or not acceptable.

    ``code`` is stable and safe for the audit trail; ``message`` is safe to show
    an administrator. Neither ever contains a claim value.
    """

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(code)


def is_tenant_guid(value: str) -> bool:
    return bool(_GUID.match(value.lower()))


# --------------------------------------------------------------------------- #
# Token verification (live adapter)
# --------------------------------------------------------------------------- #
class JwksCache:
    """Microsoft's signing keys, fetched on demand and refreshed on rotation.

    An unknown ``kid`` triggers exactly one refetch: Microsoft rotates keys, and a
    token signed with a brand-new key must not fail just because the cache is a
    few minutes old. A second miss is a refusal, not a loop.
    """

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = 0.0

    @property
    def jwks_uri(self) -> str:
        authority = self.settings.microsoft_authority.rstrip("/")
        return f"{authority}/{self.settings.microsoft_tenant_hint}/discovery/v2.0/keys"

    async def signing_key(self, kid: str) -> jwt.PyJWK:
        stale = time.monotonic() - self._fetched_at > JWKS_TTL_SECONDS
        if stale or kid not in self._keys:
            await self._refresh()
        key = self._keys.get(kid)
        if key is None:
            raise IdTokenError("id_token_key_unknown", "The sign-in token could not be verified.")
        return key

    async def _refresh(self) -> None:
        raise IdTokenError("demo_offline", "External identity is disabled in the source demo.")


async def verify_id_token(raw: str, *, settings: Settings, jwks: JwksCache) -> dict[str, Any]:
    """Verify signature, audience, issuer and lifetime; return the kept claims."""
    try:
        header = jwt.get_unverified_header(raw)
    except jwt.PyJWTError as exc:
        raise IdTokenError("id_token_malformed", "The sign-in token is malformed.") from exc
    # Pinning the algorithm closes the classic downgrade ("alg": "none" or an HMAC
    # keyed with the public key).
    if header.get("alg") != "RS256" or not header.get("kid"):
        raise IdTokenError("id_token_malformed", "The sign-in token is malformed.")

    key = await jwks.signing_key(str(header["kid"]))
    try:
        claims: dict[str, Any] = jwt.decode(
            raw,
            key=key.key,
            algorithms=["RS256"],
            audience=settings.microsoft_client_id or "",
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "iss", "aud", "tid", "nonce"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise IdTokenError("id_token_expired", "The sign-in token has expired.") from exc
    except jwt.InvalidAudienceError as exc:
        raise IdTokenError(
            "id_token_audience", "The sign-in token was issued for another application."
        ) from exc
    except jwt.InvalidSignatureError as exc:
        raise IdTokenError("id_token_signature", "The sign-in token signature is invalid.") from exc
    except jwt.PyJWTError as exc:
        raise IdTokenError("id_token_invalid", "The sign-in token could not be verified.") from exc

    tid = str(claims["tid"])
    if not is_tenant_guid(tid):
        raise IdTokenError("microsoft_tenant_invalid", "The Microsoft tenant is not valid.")
    # A v2.0 token names its own directory in the issuer. Comparing against the
    # configured authority and the token's own tid means a token minted by any
    # other issuer - or for another directory than it claims - is refused.
    authority = settings.microsoft_authority.rstrip("/")
    if claims["iss"] != f"{authority}/{tid}/v2.0":
        raise IdTokenError("id_token_issuer", "The sign-in token was issued by an unknown issuer.")

    return {name: claims[name] for name in KEPT_CLAIMS if name in claims}


# --------------------------------------------------------------------------- #
# Connection policy (service, every adapter)
# --------------------------------------------------------------------------- #
def check_connection_claims(
    claims: dict[str, Any],
    *,
    expected_nonce: str,
    tenant_hint: str,
    pinned_tenant_id: str | None,
) -> str:
    """Decide whether verified claims may complete this connection.

    Returns the Microsoft tenant id to persist. Raises :class:`IdTokenError`
    otherwise.

    * ``nonce`` - must equal the value stored with *this* OAuth state. A valid
      ``id_token`` from another round trip (a replay) carries another nonce.
    * single-tenant authority (a GUID hint) - ``tid`` must be exactly that GUID.
    * multi-tenant authority - any work or school directory, never the personal
      accounts directory.
    * a connection already bound to a directory stays bound to it; switching
      organisations requires disconnecting first.
    """
    if not claims:
        raise IdTokenError("id_token_missing", "Microsoft did not confirm the sign-in.")

    nonce = claims.get("nonce")
    if not isinstance(nonce, str) or not constant_time_equals(nonce, expected_nonce):
        raise IdTokenError(
            "id_token_nonce_mismatch", "The sign-in does not belong to this authorization request."
        )

    tid = str(claims.get("tid") or "").lower()
    if not is_tenant_guid(tid):
        raise IdTokenError("microsoft_tenant_invalid", "The Microsoft tenant is not valid.")
    if tid == PERSONAL_ACCOUNTS_TENANT_ID:
        raise IdTokenError(
            "microsoft_tenant_not_allowed", "Personal Microsoft accounts are not supported."
        )

    hint = tenant_hint.strip().lower()
    if is_tenant_guid(hint) and tid != hint:
        raise IdTokenError(
            "microsoft_tenant_mismatch",
            "The account belongs to a Microsoft organisation this installation does not accept.",
        )
    if pinned_tenant_id and tid != pinned_tenant_id.lower():
        raise IdTokenError(
            "microsoft_tenant_mismatch",
            "The connection belongs to another Microsoft organisation. Disconnect it first.",
        )
    return tid
