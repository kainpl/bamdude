"""
Bambu Lab Cloud API Service

Handles authentication and profile management with Bambu Lab's cloud services.
"""

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import NoReturn

import httpx

from backend.app.core.config import APP_VERSION

logger = logging.getLogger(__name__)

BAMBU_API_BASE = "https://api.bambulab.com"
BAMBU_API_BASE_CN = "https://api.bambulab.cn"

# How long a "Bambu still accepts this token" answer is trusted before we ask
# again. ``/cloud/status`` is polled by several components, so validating on
# every call would put a Bambu round-trip behind every settings render; a token
# does not expire on a five-minute boundary, so caching that long is free.
_VALIDATION_TTL_SECONDS = 300

# token digest -> (monotonic deadline, accepted?). Keyed by digest so a token
# never sits in a process-wide dict in the clear.
_validation_cache: dict[str, tuple[float, bool]] = {}


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def is_expiry_401(response: httpx.Response) -> bool:
    """Whether a 401 is Bambu's genuine "token expired" signal.

    Bambu answers an expired/revoked token with ``{"code":4,"error":"Please
    login.","message":""}``. Not every 401 means that: individual endpoints
    return 401 for resource-, region- or scope-specific reasons, and a working
    token still draws the occasional transient 401 (Cloudflare edge, a brief
    backend blip). Treating *any* 401 as a dead credential signs the user out on
    a single stray rejection — including one from a background poll — so we trust
    only the documented expiry body. An unparseable / unsigned 401 is
    deliberately NOT expiry (upstream #2562 + its follow-up regression).

    Shared by the Bambu Cloud and MakerWorld services — both carry the same
    token and see the same expiry body.
    """
    try:
        body = response.json()
    except Exception:
        return False
    if not isinstance(body, dict):
        return False
    if body.get("code") == 4:
        return True
    text = f"{body.get('error', '')} {body.get('message', '')}".lower()
    return "please login" in text


def invalidate_validation_cache(token: str | None = None) -> None:
    """Drop cached validation verdicts.

    Called on login/logout so a fresh token isn't judged by the previous one's
    cached verdict, and so a re-login clears a cached rejection immediately
    rather than leaving the user staring at "sign-in expired" for five minutes.
    """
    if token is None:
        _validation_cache.clear()
    else:
        _validation_cache.pop(_token_digest(token), None)


# Honest UA — never impersonate Bambu Studio / a browser in cloud calls
# (Bambu Lab's 2026-05-12 statement: modifying AGPL code is fine,
# impersonating official clients in cloud traffic is not). The +URL in
# parens makes the source unambiguous if Bambu ever audits the traffic.
_USER_AGENT = f"BamDude/{APP_VERSION} (+https://github.com/kainpl/bamdude)"

# Cloudflare protection on Bambu Lab's edge intermittently returns interstitials /
# challenges instead of the JSON the API normally produces (upstream Bambuddy
# #1575). The parse error that results is opaque — this helper detects the CF
# markers so we can surface an actionable message instead of the bare
# "Invalid response from Bambu Cloud".
_CF_INTERSTITIAL_USER_MESSAGE = (
    "Bambu Cloud is temporarily blocking automated requests from your network. "
    "This is a Cloudflare protection on Bambu Lab's side, not a BamDude issue. "
    "Please wait a few minutes and try again. If it persists, signing in to "
    "bambulab.com once from a browser on the same network usually clears the "
    "challenge."
)


def _detect_cloudflare_challenge(response) -> str | None:
    """Return a user-actionable message when the response is a Cloudflare
    challenge / mitigation page instead of the JSON the API normally returns.

    Triggers on any of:
      - body contains "Just a moment..." (CF interactive challenge title)
      - body contains "challenges.cloudflare.com" (CF turnstile widget src)
      - HTTP 403 with a "cf-mitigated" response header (CF blocked)
      - HTTP 503 with a "cf-ray" response header (CF Under Attack mode)

    Returns ``None`` when the response doesn't look like a CF challenge — callers
    fall through to their existing error path.
    """
    try:
        body = response.text or ""
    except Exception:
        body = ""
    if "Just a moment..." in body or "challenges.cloudflare.com" in body:
        return _CF_INTERSTITIAL_USER_MESSAGE
    try:
        status = int(getattr(response, "status_code", 0) or 0)
    except (TypeError, ValueError):
        status = 0
    headers = getattr(response, "headers", {}) or {}
    if status == 403 and "cf-mitigated" in headers:
        return _CF_INTERSTITIAL_USER_MESSAGE
    if status == 503 and "cf-ray" in headers:
        return _CF_INTERSTITIAL_USER_MESSAGE
    return None


# Bambu's own anti-abuse layer — distinct from the Cloudflare edge above —
# answers a request it has flagged with HTTP 418 and a challenge body:
#
#     {"captchaId": "...", "error": "We need you to confirm you are not a robot"}
#
# The flag is keyed to the source IP and covers the region as a whole: the same
# 418 turns up on the login endpoint and on the design-service endpoints the
# MakerWorld import uses. It clears on its own after a few hours of quiet
# traffic, and there is no server-side solve — a CAPTCHA is designed to be
# unanswerable without a real browser, and the challenge id is of no use to us
# because we have nowhere to render the widget.
#
# ⚠️ It arrives as perfectly well-formed JSON, so ``_detect_cloudflare_challenge``
# above never fires on it, and the generic error path then lifted Bambu's own
# sentence out of ``error`` and showed it as a bare toast — "We need you to
# confirm you are not a robot", with no challenge, no explanation and nothing to
# click. Reported as a BamDude bug, understandably.
_CAPTCHA_HTTP_STATUS = 418

# Markers that identify a 418 as the CAPTCHA challenge rather than some other
# refusal. ``captchaId`` is the reliable one; the wording is matched too because
# Bambu has shipped the challenge under more than one phrasing.
_CAPTCHA_BODY_MARKERS = ("captchaid", "captcha", "robot")

CAPTCHA_USER_MESSAGE = (
    "Bambu Cloud is challenging this network with a CAPTCHA before it will accept a sign-in, "
    "and there is no way to answer it from BamDude. Your email and password are not the "
    "problem. The block is tied to your public IP address and normally clears by itself within "
    "a few hours – retrying repeatedly extends it. To sign in now, use 'Use access token "
    "instead' and paste a token taken from a browser session."
)

# How long to stop sending sign-in requests to a Bambu region after it answered
# with a CAPTCHA challenge. Four attempts in eighteen seconds is exactly the
# traffic pattern that deepens the block: every extra request is more evidence
# for the thing that flagged us. Five minutes is short against the hours the
# block itself lasts — the point is not to wait it out here, only to stop us
# making it worse while the user reads the explanation.
_CAPTCHA_COOLOFF_SECONDS = 300.0

# API base URL -> monotonic time its cool-off expires. ⚠️ Keyed by base URL
# because the block lives at the edge in front of ONE region: being challenged
# on api.bambulab.com says nothing about api.bambulab.cn.
_captcha_blocked_until: dict[str, float] = {}


def is_captcha_challenge(response) -> bool:
    """Whether Bambu answered with an anti-abuse CAPTCHA challenge.

    ⚠️ Requires the 418 status **and** a challenge marker in the body, so a bare
    418 is not reported to the user as "solve a CAPTCHA" — that would send them
    looking for a widget that was never there, which is the exact confusion this
    exists to end. A caller that wants to say something about an unmarked 418
    must handle it itself.

    Shared by the Bambu Cloud and MakerWorld services: same edge, same body.
    """
    try:
        status = int(getattr(response, "status_code", 0) or 0)
    except (TypeError, ValueError):
        return False
    if status != _CAPTCHA_HTTP_STATUS:
        return False
    try:
        data = response.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        # Field *names* count as well as their text: the challenge is identified
        # by carrying a ``captchaId`` at all, whatever that field says.
        parts = [str(key) for key in data]
        parts += [str(data[key]) for key in ("captchaId", "error", "message", "detail") if data.get(key)]
        haystack = " ".join(parts).lower()
    else:
        # Not JSON, or not an object — fall back to the raw body so a challenge
        # served as HTML is still recognised rather than reported as an
        # unexplained failure.
        try:
            haystack = (response.text or "").lower()
        except Exception:
            return False
    return any(marker in haystack for marker in _CAPTCHA_BODY_MARKERS)


def captcha_cooloff_active(base_url: str) -> bool:
    """Whether sign-in requests to ``base_url`` are still held back after a
    challenge. Expired entries are dropped on the way past, so the map cannot
    grow past one entry per region."""
    deadline = _captcha_blocked_until.get(base_url)
    if deadline is None:
        return False
    if time.monotonic() >= deadline:
        del _captcha_blocked_until[base_url]
        return False
    return True


def note_captcha_challenge(base_url: str) -> None:
    """Start the cool-off for ``base_url`` after a challenge was seen."""
    _captcha_blocked_until[base_url] = time.monotonic() + _CAPTCHA_COOLOFF_SECONDS


# Default ``version`` query param for the ``/v1/iot-service/api/slicer/setting``
# endpoint subtree — the plural GET for the list, the singular GET/DELETE for a
# specific preset by setting_id, and the POST for create all require it. Without
# it the API returns HTTP 400 "field 'version' is not set" (non-matching formats
# like "bambuddy-1.0" return HTTP 422 "Invalid input parameters"). The endpoint
# validates the XX.YY.ZZ.WW format only; any value within the format gives the
# same response. We send a neutral placeholder instead of an actual Bambu Studio
# release so we're not claiming to be a specific BS build. Routes/cloud.py imports
# this so the route-side default stays in sync.
_SLICER_API_VERSION = "1.0.0.0"


class BambuCloudError(Exception):
    """Base exception for Bambu Cloud errors.

    ``status_code`` carries the upstream HTTP status when the failure came from
    a response rather than from the transport, so callers can tell an expected
    "this preset isn't in the catalog" 400 apart from an expired token or a
    cloud outage. It stays ``None`` for connection-level failures.
    """

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class BambuCloudAuthError(BambuCloudError):
    """Bambu refused the credential: not signed in, or the session expired and
    could not be renewed. Never raised because Bambu could not be reached — a
    network failure says nothing about the stored token."""

    pass


class BambuCloudNameTaken(BambuCloudError):
    """An edit would rename a preset onto a name another of this account's presets holds.

    Our own check, made before anything is deleted: Bambu is never asked, so it is
    the caller's to change, not an upstream failure (409 ``preset_name_taken``).
    """

    def __init__(self, message: str):
        super().__init__(message, status_code=409)


class BambuCloudUpdateFailed(BambuCloudError):
    """An edit whose new copy was not saved, or not confirmed, after the old preset was deleted (upstream #3930).

    ``restored_setting_id`` is the id under which the old preset was created
    again from what was read before the delete; None when that failed too, or
    when whether the copy was saved could not be found out (nothing is posted
    again then: it could make a second preset). Either way the old id is gone.
    """

    def __init__(self, message: str, *, restored_setting_id: str | None, status_code: int | None = None):
        super().__init__(message, status_code=status_code)
        self.restored_setting_id = restored_setting_id
        # The type of the preset the edit was for (``update_setting`` fills it in): a preset
        # lost with no new id is created again as this type only.
        self.preset_type: str | None = None


def _is_refusal(exc: BambuCloudError) -> bool:
    """Bambu answered and said no (a 4xx in its words, or the sign-in): the request changed nothing.

    An error with no status is no verdict: Bambu could not be reached, answered
    5xx or sent no JSON, and the request may have been carried out all the same.
    """
    if isinstance(exc, BambuCloudAuthError):
        return True
    return exc.status_code is not None and 400 <= exc.status_code < 500


def _raise_unconfirmed(cause: BambuCloudError | None, source: Exception | None = None) -> NoReturn:
    """An edit whose copy may or may not be saved: nothing is restored, the person is sent to the list."""
    if cause is None:
        raise BambuCloudUpdateFailed(_NO_ID_UNCONFIRMED, restored_setting_id=None) from source
    raise BambuCloudUpdateFailed(
        f"Failed to update setting: {cause}. Whether it was saved could not be confirmed – check the preset list.",
        restored_setting_id=None,
    ) from source


def cloud_setting_id(data) -> str | None:
    """The ``setting_id`` of a preset Bambu Cloud saved, from its answer; None when it names none."""
    if not isinstance(data, dict):
        return None
    return data.get("setting_id") or (data.get("data") or {}).get("setting_id") or None


# An edit's copy Bambu answered without naming it, and the list could not name it either.
_NO_ID_UNCONFIRMED = "Bambu Cloud did not say under which id it saved the edit – check the preset list."

# How long a copy whose answer was lost is given to appear in the list before it is read
# a second time: Bambu's list may lag behind a preset it has just saved.
_LIST_LAG_SECONDS = 2.0

# What an ``on_auth_failure`` handler may answer after Bambu's expiry 401.
# ``RENEWED``: the refresh token bought a new access token, now loaded in this
# service — the request is worth repeating once. ``RENEW_UNREACHABLE``: the
# renewal could not reach Bambu, so nothing is known about the credential.
# Anything else (``None`` included): the credential is dead.
RENEWED = "renewed"
RENEW_UNREACHABLE = "unreachable"


def _raise_unreachable(response, cause: Exception | None = None) -> NoReturn:
    """Bambu answered, but not with an answer: a 5xx, or a page where JSON
    belongs. The error carries no ``status_code`` — it is no verdict on the
    token."""
    challenge = _detect_cloudflare_challenge(response)
    if challenge:
        raise BambuCloudError(challenge) from cause
    raise BambuCloudError(f"Bambu Cloud could not be reached (it answered HTTP {response.status_code})") from cause


def _cloud_json(response):
    """The JSON body of an answer whose status was already checked."""
    try:
        return response.json()
    except Exception as exc:
        _raise_unreachable(response, exc)


#: How much of a refusal's body goes to the person and to the log.
_REFUSAL_BODY_CHARS = 500


def _refusal_text(response, action: str) -> str:
    """Why Bambu refused ``action`` (a 4xx): its own words, else the status with the body it sent.

    Bambu does not always put the reason under ``message`` or ``error``; a bare "HTTP 422" left
    nothing to find the cause by (upstream #4001). The log gets the body either way."""
    try:
        data = response.json()
    except Exception:
        data = None
    body = json.dumps(data, ensure_ascii=False, default=str)[:_REFUSAL_BODY_CHARS] if data else ""
    logger.warning("Bambu Cloud refused the preset %s: HTTP %s %s", action, response.status_code, body or "(no JSON)")
    if isinstance(data, dict):
        text = data.get("message") or data.get("error")
        if text:
            return str(text)
    return f"HTTP {response.status_code}: {body}" if body else f"HTTP {response.status_code}"


#: An element of a list Bambu Studio joins by commas: a number, a percent, ``nil``, a point.
_COMMA_ELEMENT = re.compile(r"(?:nil|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?%?|-?\d+(?:\.\d+)?x-?\d+(?:\.\d+)?)")

#: The settings that hold a list of choices (``coEnums`` in Bambu Studio's PrintConfig.cpp,
#: 02.09.02.65, and the filament's own copies of them). Studio reads them back split at the
#: commas, so a quoted or ``;``-joined list is no choice it knows.
_CHOICE_LISTS = frozenset(
    {
        "cooling_slowdown_logic",
        "default_nozzle_volume_type",
        "extruder_nozzle_volume_type",
        "extruder_type",
        "filament_metal_stickiness",
        "filament_scarf_seam_type",
        "filament_z_hop_types",
        "nozzle_volume_type",
        "overhang_fan_threshold",
        "overhang_threshold_participating_cooling",
        "z_hop_types",
    }
)

#: The settings that hold a list of strings (``coStrings`` there). Studio splits them at the ``;``,
#: whatever is in them: the AMS types of ``filament_dev_ams_drying_ams_limitations`` look like numbers.
_STRING_LISTS = frozenset(
    {
        "compatible_machine_expression_group",
        "compatible_printers",
        "compatible_prints",
        "compatible_process_expression_group",
        "default_filament_colour",
        "default_filament_profile",
        "different_settings_to_system",
        "extruder_ams_count",
        "extruder_colour",
        "extruder_nozzle_stats",
        "extruder_nozzle_stats_new",
        "extruder_variant_list",
        "filament_colour",
        "filament_colour_type",
        "filament_dev_ams_drying_ams_limitations",
        "filament_dev_value_count",
        "filament_diameter_map",
        "filament_end_gcode",
        "filament_extruder_variant",
        "filament_ids",
        "filament_mixed_components",
        "filament_mixed_gradient_curve",
        "filament_mixed_gradient_range",
        "filament_mixed_sublayer_ratios",
        "filament_multi_colour",
        "filament_prime_tower_speed_factor_curve",
        "filament_settings_id",
        "filament_start_gcode",
        "filament_type",
        "filament_vendor",
        "inherits_group",
        "post_process",
        "preset_names",
        "print_compatible_printers",
        "print_extruder_variant",
        "printer_extruder_variant",
        "upward_compatible_machine",
        "volumetric_speed_coefficients",
    }
)

#: The settings with a list of points per extruder (``coPointsGroups``), split at the ``#``.
_POINT_GROUPS = frozenset({"extruder_printable_area"})


def _studio_quote(text: str) -> str:
    """One element of a string list as Studio's ``escape_strings_cstyle`` writes it."""
    if not any(c in text for c in ' \t\\"\r\n'):
        return text
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "\\r").replace("\n", "\\n")
    return f'"{escaped}"'


def _studio_value(key: str, value: object) -> str | None:
    """A preset value as the string Studio sends for it; None leaves it out."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, list):
        items = ["nil" if item is None else _studio_value(key, item) or "" for item in value]
        if key in _POINT_GROUPS:
            return "#".join(item.strip() for item in items)
        # A setting neither list names is of numbers, flags or points – or a newer Studio's: its
        # values tell.
        if key in _CHOICE_LISTS or (
            key not in _STRING_LISTS and items and all(_COMMA_ELEMENT.fullmatch(item.strip()) for item in items)
        ):
            return ",".join(item.strip() for item in items)
        if items == [""]:
            return '""'
        return ";".join(_studio_quote(item) for item in items)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def studio_setting_strings(setting: dict) -> dict[str, str]:
    """A preset's values as strings, the only form Bambu Cloud takes (upstream #4001).

    It answers 422 "Invalid input parameters" to a preset with any other value. Studio writes each
    one out (``220,220``, ``"Direct Drive Standard";"Direct Drive High Flow"``); a preset pasted
    into the JSON editor, imported from a file, applied from a template or pushed from the local
    ones holds lists and numbers. A string is written already and goes as it is."""
    written = ((key, _studio_value(key, value)) for key, value in setting.items())
    return {key: text for key, text in written if text is not None}


_shared_http_client: httpx.AsyncClient | None = None


def set_shared_http_client(client: httpx.AsyncClient | None) -> None:
    """Register an app-scoped ``httpx.AsyncClient`` so per-request
    ``BambuCloudService`` instances can reuse its connection pool.

    Pass ``None`` during shutdown to unregister. The service only holds a
    reference (never closes a client it does not own), so region + token
    state still stays per-request — this only shares the transport pool.
    """
    global _shared_http_client
    _shared_http_client = client


class BambuCloudService:
    """Service for interacting with Bambu Lab Cloud API."""

    def __init__(
        self,
        region: str = "global",
        client: httpx.AsyncClient | None = None,
        on_auth_failure: Callable[[], Awaitable[None]] | None = None,
    ):
        self.base_url = BAMBU_API_BASE if region == "global" else BAMBU_API_BASE_CN
        self.access_token: str | None = None
        self.refresh_token: str | None = None
        self.token_expiry: datetime | None = None
        # Fired once when Bambu answers its genuine expiry 401 to a call we made
        # with a stored token — the credential is dead and the caller wants to
        # record that. ``build_authenticated_cloud`` wires this to the persisted
        # flag, so every route that builds a service through it gets
        # invalidation for free rather than each one noticing 401s for itself.
        self._on_auth_failure = on_auth_failure
        self._auth_failure_reported = False
        # What the handler answered the last time it ran (see ``RENEWED``).
        self._auth_failure_outcome: str | None = None
        # Why the last ``refresh_access_token`` failed: ``RENEW_UNREACHABLE``
        # when Bambu could not be reached, None when it refused or succeeded.
        self.last_refresh_failure: str | None = None
        # Prefer an explicitly-injected client (tests), else fall back to the
        # app-scoped shared client (production), and finally create our own so
        # scripts / tests that skip the lifespan still get a working service.
        if client is not None:
            self._client = client
            self._owns_client = False
        elif _shared_http_client is not None:
            self._client = _shared_http_client
            self._owns_client = False
        else:
            self._client = httpx.AsyncClient(timeout=30.0)
            self._owns_client = True

    @property
    def is_authenticated(self) -> bool:
        """Whether a credential is *loaded* — NOT whether Bambu accepts it.

        Bambu's access token is opaque (no JWT claims to read an expiry out of),
        so the only authority on whether it still works is Bambu. This used to
        pretend otherwise: ``set_token`` stamped ``token_expiry = now + 30 days``
        every time a stored token was loaded, which re-derived the expiry from
        *now* on every request and made this property incapable of ever returning
        False. The UI reported "connected" indefinitely while every cloud call
        401'd (upstream #2562).

        ``token_expiry`` is now only set when we genuinely know it. Callers that
        need to know the token still *works* must ask Bambu — see
        :meth:`validate_token` — or react to the 401 that surfaces.
        """
        if not self.access_token:
            return False
        return not (self.token_expiry and datetime.now(timezone.utc) > self.token_expiry)

    async def _note_response(self, response: httpx.Response) -> bool:
        """Record Bambu's genuine token-expiry 401 as "this credential is dead".

        Returns ``True`` only for the real expiry signal (see
        :func:`is_expiry_401`); a plain/transient 401 returns ``False`` and is
        left alone so it can't durably sign the user out. The durable flag is
        written at most once per service instance so a route making several calls
        doesn't write it repeatedly.
        """
        if response.status_code != 401:
            return False
        if not is_expiry_401(response):
            logger.info(
                "Bambu Cloud returned 401 without the expiry signature — treating as transient, "
                "not signing the stored token out"
            )
            return False
        if self._on_auth_failure is None or self._auth_failure_reported:
            return True
        self._auth_failure_reported = True
        expired_token = self.access_token
        self._auth_failure_outcome = None
        try:
            outcome = await self._on_auth_failure()
            self._auth_failure_outcome = outcome if isinstance(outcome, str) else None
        except Exception:
            # Recording the failure is best-effort — the caller still needs the
            # real error (a 401) rather than a bookkeeping exception on top.
            logger.exception("Failed to record Bambu Cloud auth failure")
            return True
        if expired_token:
            if self._auth_failure_outcome is None:
                # A real expiry that was not renewed: status checks need not
                # ask Bambu again for a while. Written only now — a renewal
                # that could not reach Bambu proves nothing about the token,
                # and a cached "rejected" would present as "sign-in expired".
                _validation_cache[_token_digest(expired_token)] = (time.monotonic() + _VALIDATION_TTL_SECONDS, False)
            elif self._auth_failure_outcome == RENEWED:
                invalidate_validation_cache(expired_token)
        return True

    async def _send(self, call):
        """One request made with the stored token; returns Bambu's answer.

        ``call`` performs the request and is invoked again for the single
        repeat, so it must read the headers when called. Three things never
        come back as an answer:

        * the request could not be made, or Bambu answered 5xx — it could not
          be reached (``BambuCloudError`` without a verdict on the token);
        * Bambu's expiry 401 that the refresh token renewed — the request is
          repeated once with the new token, and the caller sees only its answer;
        * Bambu's expiry 401 otherwise — ``BambuCloudAuthError``, or, when the
          renewal itself could not reach Bambu, the unreachable error again.
        """
        for attempt in range(2):
            try:
                response = await call()
            except httpx.HTTPError as exc:
                raise BambuCloudError(f"Bambu Cloud could not be reached: {exc}") from exc
            if attempt == 1 and response.status_code == 401 and is_expiry_401(response):
                # The token was renewed a moment ago and Bambu still answers
                # "expired". One renewal per request: no second refresh token
                # is spent on the repeat, and nothing is marked — the sign-in
                # was renewed, it is this request that Bambu keeps refusing.
                raise BambuCloudAuthError("Bambu Cloud session expired")
            if not await self._note_response(response):
                break
            if self._auth_failure_outcome == RENEWED and attempt == 0:
                continue
            if self._auth_failure_outcome == RENEW_UNREACHABLE:
                raise BambuCloudError(
                    "Bambu Cloud could not be reached to renew the expired sign-in. Try again shortly."
                )
            raise BambuCloudAuthError("Bambu Cloud session expired")
        if response.status_code >= 500:
            _raise_unreachable(response)
        return response

    async def validate_token(self) -> bool | None:
        """Ask Bambu whether the loaded token is still accepted.

        ``True`` accepted, ``False`` rejected (a signed expiry 401), ``None``
        unknown — Bambu was unreachable, answered 5xx, or returned a 4xx that
        isn't the expiry signature.

        ``None`` must never be treated as "invalid": a Bambu outage or a
        Cloudflare interstitial would otherwise sign every user out of a
        perfectly good session. Callers report their last known state instead.
        """
        if not self.access_token:
            return False

        digest = _token_digest(self.access_token)
        cached = _validation_cache.get(digest)
        if cached and cached[0] > time.monotonic():
            return cached[1]

        try:
            response = await self._client.get(
                f"{self.base_url}/v1/design-user-service/my/preference",
                headers=self._get_headers(),
                timeout=15.0,
            )
        except httpx.HTTPError as exc:
            logger.info("Could not reach Bambu Cloud to validate the stored token: %s", exc)
            return None

        if response.status_code == 401:
            # Only a 401 carrying Bambu's expiry signature is a real sign-out.
            # A signature-less 401 here is transient/edge noise — report unknown
            # (last-known state) rather than expiring a working session.
            expired = await self._note_response(response)
            if not expired:
                return None
            if self._auth_failure_outcome == RENEWED:
                return True  # the refresh token bought a new access token
            if self._auth_failure_outcome == RENEW_UNREACHABLE:
                return None  # the renewal could not reach Bambu — unknown
            return False
        if response.status_code >= 500:
            logger.info(
                "Bambu Cloud returned %s while validating the token — treating as unknown", response.status_code
            )
            return None
        if response.status_code != 200:
            # 4xx that isn't 401 (403, 418 Cloudflare challenge, 429): the token
            # itself was not rejected, so don't declare it dead.
            logger.info(
                "Bambu Cloud returned %s while validating the token — treating as unknown", response.status_code
            )
            return None

        _validation_cache[digest] = (time.monotonic() + _VALIDATION_TTL_SECONDS, True)
        return True

    def _get_headers(self) -> dict:
        """Get headers for authenticated requests."""
        headers = {
            "Content-Type": "application/json",
            "User-Agent": _USER_AGENT,
        }
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        return headers

    def _captcha_refusal(self) -> dict:
        """The result every sign-in call returns while Bambu is challenging us.

        ⚠️ ``reason`` is what lets the UI tell this apart from a wrong password
        and render the explanation beside the access-token route, instead of
        flashing Bambu's own one-liner as a toast that then disappears.
        """
        return {
            "success": False,
            "needs_verification": False,
            "reason": "captcha",
            "message": CAPTCHA_USER_MESSAGE,
        }

    def _captcha_cooloff_holds(self, origin: str | None = None) -> bool:
        """Whether to refuse a sign-in locally because Bambu just challenged us.

        ⚠️ Keyed by the origin the call actually goes to. The TOTP step talks to
        ``bambulab.com`` while everything else talks to ``api.bambulab.com``, and
        a challenge seen on one must not strand somebody halfway through a
        two-factor sign-in on the other.
        """
        origin = origin or self.base_url
        if not captcha_cooloff_active(origin):
            return False
        logger.warning(
            "Bambu Cloud is challenging this network with a CAPTCHA - not sending the sign-in to %s. "
            "The challenge cannot be answered from BamDude and normally clears within a few hours.",
            origin,
        )
        return True

    def _note_captcha(self, response, origin: str | None = None) -> bool:
        """Record and log a CAPTCHA challenge. Returns whether it was one."""
        if not is_captcha_challenge(response):
            return False
        origin = origin or self.base_url
        logger.warning(
            "Bambu Cloud is challenging this network with a CAPTCHA (HTTP %s from %s). Sign-in cannot "
            "complete until the challenge clears; pausing sign-in requests for %.0fs so retries do not "
            "extend the block.",
            response.status_code,
            origin,
            _CAPTCHA_COOLOFF_SECONDS,
        )
        note_captcha_challenge(origin)
        return True

    async def login_request(self, email: str, password: str) -> dict:
        """
        Initiate login - this will trigger either email verification or TOTP prompt.

        Returns dict with login status, verification type, and tfaKey if needed.
        """
        if self._captcha_cooloff_holds():
            return self._captcha_refusal()
        try:
            response = await self._client.post(
                f"{self.base_url}/v1/user-service/user/login",
                headers={"Content-Type": "application/json"},
                json={
                    "account": email,
                    "password": password,
                },
            )

            if self._note_captcha(response):
                return self._captcha_refusal()

            # A 5xx or a page where JSON belongs is Bambu failing, not a wrong
            # password: it is raised (502 at the route), never returned as a
            # failed sign-in.
            if response.status_code >= 500:
                _raise_unreachable(response)
            try:
                data = response.json()
            except Exception as json_err:
                logger.error("Failed to parse login response: %s, body: %s", json_err, response.text[:500])
                _raise_unreachable(response, json_err)
            logger.debug(
                f"Login response: status={response.status_code}, loginType={data.get('loginType')}, hasTfaKey={'tfaKey' in data}"
            )

            # No _note_response here: this is the LOGIN call. There is no stored
            # credential to invalidate yet, and a 401 means "wrong password",
            # which the branches below already surface.
            if response.status_code == 200:
                login_type = data.get("loginType")
                tfa_key = data.get("tfaKey")

                # TOTP authentication required
                if login_type == "tfa" or (tfa_key and login_type != "verifyCode"):
                    return {
                        "success": False,
                        "needs_verification": True,
                        "verification_type": "totp",
                        "tfa_key": tfa_key,
                        "message": "Enter the code from your authenticator app",
                    }

                # Email verification required
                if login_type == "verifyCode":
                    return {
                        "success": False,
                        "needs_verification": True,
                        "verification_type": "email",
                        "tfa_key": None,
                        "message": "Verification code sent to email",
                    }

                # Direct login success (rare, usually needs 2FA)
                if "accessToken" in data:
                    self._set_tokens(data)
                    return {"success": True, "needs_verification": False, "message": "Login successful"}

            # Handle specific error codes
            error_msg = data.get("message") or data.get("error") or "Login failed"
            return {"success": False, "needs_verification": False, "message": error_msg}

        except BambuCloudError:
            raise
        except httpx.HTTPError as e:
            logger.error("Login request failed: %s", e)
            raise BambuCloudError(f"Bambu Cloud could not be reached: {e}") from e
        except Exception as e:
            # Not a refusal of the password either — an answer we cannot read.
            logger.error("Login request failed: %s", e)
            raise BambuCloudError(f"Unexpected response from Bambu Cloud: {e}") from e

    async def verify_code(self, email: str, code: str) -> dict:
        """
        Complete login with email verification code.
        """
        if self._captcha_cooloff_holds():
            return self._captcha_refusal()
        try:
            response = await self._client.post(
                f"{self.base_url}/v1/user-service/user/login",
                headers={"Content-Type": "application/json"},
                json={
                    "account": email,
                    "code": code,
                },
            )

            if self._note_captcha(response):
                return self._captcha_refusal()

            if response.status_code >= 500:
                _raise_unreachable(response)
            try:
                data = response.json()
            except Exception as json_err:
                logger.error("Failed to parse email-verify response: %s, body: %s", json_err, response.text[:500])
                _raise_unreachable(response, json_err)
            logger.debug("Email verify response: status=%s, hasToken=%s", response.status_code, "accessToken" in data)

            if response.status_code == 200 and "accessToken" in data:
                self._set_tokens(data)
                return {"success": True, "message": "Login successful"}

            return {"success": False, "message": data.get("message", "Verification failed")}

        except BambuCloudError:
            raise
        except httpx.HTTPError as e:
            logger.error("Email verification failed: %s", e)
            raise BambuCloudError(f"Bambu Cloud could not be reached: {e}") from e
        except Exception as e:
            logger.error("Email verification failed: %s", e)
            raise BambuCloudError(f"Unexpected response from Bambu Cloud: {e}") from e

    async def _fetch_csrf_token(self, web_origin: str) -> str | None:
        """Seed the ``bbl_csrf_token`` cookie and return its value (#2696).

        Bambu added double-submit CSRF protection to the ``bambulab.com`` web
        origin. A POST without the cookie is refused ``403 {"error": "CSRF
        error: missing_cookie"}`` **before the body is looked at**; with the
        cookie but no matching header it becomes ``missing_header``. Only
        ``GET /api/csrf`` mints one — the sign-in *page* sets nothing but
        Cloudflare's ``__cf_bm``, so landing there first does not help.

        Re-fetched per verification rather than cached: this client is
        process-wide and long-lived, so a stale cookie could disagree with the
        header we send — and the failure mode of that is the same misleading
        "Invalid code".
        """
        try:
            response = await self._client.get(
                f"{web_origin}/api/csrf",
                headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
            )
        except Exception as e:
            logger.warning("Failed to fetch Bambu Cloud CSRF token: %s", e)
            return None
        # httpx stores the Set-Cookie on the shared jar, which is also what makes
        # the cookie ride along on the POST below — the value is read here only
        # to echo it back in the header.
        try:
            token = self._client.cookies.get("bbl_csrf_token")
        except Exception:  # multiple cookies of that name across domains
            token = None
        if not token:
            logger.warning(
                "Bambu Cloud CSRF endpoint returned no bbl_csrf_token (status %s)",
                response.status_code,
            )
        return token

    async def verify_totp(self, tfa_key: str, code: str) -> dict:
        """
        Complete login with TOTP code from authenticator app.

        Args:
            tfa_key: The tfaKey returned from initial login request
            code: 6-digit TOTP code from authenticator app
        """
        try:
            # TFA endpoint is on bambulab.com, NOT api.bambulab.com.
            # Earlier versions sent Chrome UA + Origin + Referer +
            # Accept-Language headers under the assumption Cloudflare's
            # WAF would block plain-UA traffic — verified 2026-05-12
            # that ``BamDude/<ver>`` returns the expected HTTP 400
            # application-level error (no Cloudflare interstitial), so
            # the spoof was unnecessary. Removed in line with Bambu's
            # 2026-05-12 cloud-access policy ("modifying AGPL code is
            # allowed, impersonating official clients is not").
            web_origin = "https://bambulab.cn" if "bambulab.cn" in self.base_url else "https://bambulab.com"
            tfa_url = f"{web_origin}/api/sign-in/tfa"

            # ⚠️ Keyed on the web origin, not on ``self.base_url``. This step is
            # the only one that talks to bambulab.com, and a challenge seen on
            # api.bambulab.com must not strand somebody halfway through a
            # two-factor sign-in here.
            if self._captcha_cooloff_holds(web_origin):
                return self._captcha_refusal()

            # #2696: the web origin is CSRF-protected (double submit). Without
            # both halves the endpoint 403s before it ever evaluates the code,
            # which surfaced as a permanent, misleading "Invalid code" whatever
            # the user typed. api.bambulab.com — where every other call in this
            # service goes, including the email-code 2FA path — is not gated,
            # which is exactly why only authenticator sign-ins broke.
            csrf_token = await self._fetch_csrf_token(web_origin)
            if not csrf_token:
                return {
                    "success": False,
                    "message": (
                        "Could not obtain a security token from Bambu Cloud. "
                        "Check the server's internet access and try again."
                    ),
                }

            response = await self._client.post(
                tfa_url,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/plain, */*",
                    "User-Agent": _USER_AGENT,
                    # Echo of the bbl_csrf_token cookie httpx just stored. Both
                    # halves are required; the cookie alone yields
                    # "missing_header".
                    "x-bbl-csrf-token": csrf_token,
                },
                json={
                    "tfaKey": tfa_key,
                    "tfaCode": code,
                },
            )

            logger.debug(
                f"TOTP verify response: status={response.status_code}, body={response.text[:200] if response.text else '(empty)'}"
            )

            if self._note_captcha(response, web_origin):
                return self._captcha_refusal()

            # A 5xx is Bambu failing, not a wrong code (502 at the route).
            if response.status_code >= 500:
                _raise_unreachable(response)

            # Handle empty response
            if not response.text or not response.text.strip():
                logger.warning("TOTP verification returned empty response (status %s)", response.status_code)
                return {"success": False, "message": "Bambu Cloud returned empty response. Please try again."}

            try:
                data = response.json()
            except Exception as json_err:
                logger.error("Failed to parse TOTP response: %s, body: %s", json_err, response.text[:500])
                cf_message = _detect_cloudflare_challenge(response)
                return {"success": False, "message": cf_message or "Invalid response from Bambu Cloud"}

            # Token might be in accessToken, token field, or cookies
            access_token = data.get("accessToken") or data.get("token")

            # Also check cookies for token
            if not access_token:
                for cookie in response.cookies:
                    if "token" in cookie.lower():
                        access_token = response.cookies.get(cookie)
                        break

            if response.status_code == 200 and access_token:
                self.access_token = access_token
                self.refresh_token = data.get("refreshToken")
                # Expiry left unset: Bambu does not tell us when the token dies
                # and the token is opaque, so any value here would be invented.
                self.token_expiry = None
                invalidate_validation_cache(access_token)
                return {"success": True, "message": "Login successful"}

            # A CSRF rejection means the code was never evaluated (#2696). It
            # used to fall through to the generic path below and read as
            # "Invalid code", which sends people chasing clock drift and
            # leading-zero parsing for a request Bambu had already refused.
            csrf_error = data.get("error", "") if isinstance(data.get("error"), str) else ""
            if "csrf" in csrf_error.lower() or data.get("reason") in ("missing_cookie", "missing_header"):
                logger.error("Bambu Cloud rejected the TOTP request on CSRF grounds: %s", response.text[:200])
                return {
                    "success": False,
                    "message": (
                        "Bambu Cloud refused the request before checking the code (security-token "
                        "mismatch). Try signing in again."
                    ),
                }

            # Provide helpful error message
            error_msg = data.get("message", "")
            if "expired" in error_msg.lower():
                return {"success": False, "message": "TOTP session expired. Please try logging in again."}
            if not error_msg:
                error_msg = f"TOTP verification failed (status {response.status_code})"

            return {"success": False, "message": error_msg}

        except BambuCloudError:
            raise
        except httpx.HTTPError as e:
            # The code was never looked at: say Bambu could not be reached
            # (502 at the route) rather than return it as a failed code.
            logger.error("TOTP verification failed: %s", e)
            raise BambuCloudError(f"Bambu Cloud could not be reached: {e}") from e
        except Exception as e:
            logger.error("TOTP verification failed: %s", e)
            # Return error instead of raising - don't trigger 401/500
            return {"success": False, "message": f"TOTP verification error: {e}"}

    def _set_tokens(self, data: dict):
        """Set tokens from login response."""
        self.access_token = data.get("accessToken")
        self.refresh_token = data.get("refreshToken")
        # Token typically valid for ~3 months, but we'll refresh more often
        self.token_expiry = None
        if self.access_token:
            invalidate_validation_cache(self.access_token)

    def set_token(self, access_token: str):
        """Load a stored access token.

        This used to stamp ``token_expiry = now + 30 days`` — re-derived from
        *now* on every request, for a token of entirely unknown age. That made
        ``is_authenticated`` a permanent True and is why the UI went on reporting
        "connected" long after Bambu had stopped accepting the token. A stored
        token's remaining life is unknowable from the token alone, so we record
        no expiry and let Bambu be the authority (upstream #2562).
        """
        self.access_token = access_token
        self.token_expiry = None

    def set_refresh_token(self, refresh_token: str | None):
        """Load a stored refresh token (spec A §3 hardening)."""
        self.refresh_token = refresh_token

    async def refresh_access_token(self) -> bool:
        """Exchange the refresh token for a fresh access/refresh pair.

        ``POST /v1/user-service/user/refreshtoken`` is community-documented
        (BS's own refresh lives inside the closed NetworkAgent DLL; the token
        payload contract — accessToken/refreshToken/expiresIn — matches BS's
        ``TokenResp`` in HttpServer.cpp). Because the endpoint is unofficial,
        every failure — transport, rejection, or an unexpected body shape —
        returns False and leaves the current tokens untouched, so the caller
        falls back to the existing re-login path and nothing gets worse.

        ``last_refresh_failure`` says which kind of False it was: a failure to
        reach Bambu (transport, 5xx, a page where JSON belongs) sets it to
        ``RENEW_UNREACHABLE`` and proves nothing about the credential; a
        refusal, a missing refresh token or a 200 without a token leaves it
        None — the credential is not renewable.
        """
        self.last_refresh_failure = None
        if not self.refresh_token:
            return False
        old_access = self.access_token
        try:
            response = await self._client.post(
                f"{self.base_url}/v1/user-service/user/refreshtoken",
                headers={"User-Agent": _USER_AGENT, "Content-Type": "application/json"},
                json={"refreshToken": self.refresh_token},
                timeout=15.0,
            )
        except httpx.HTTPError as exc:
            logger.info("Bambu Cloud token refresh failed (transport): %s", exc)
            self.last_refresh_failure = RENEW_UNREACHABLE
            return False
        if (
            response.status_code >= 500
            or response.status_code in (_CAPTCHA_HTTP_STATUS, 429)
            or _detect_cloudflare_challenge(response)
        ):
            # Bambu (or the edge in front of it) did not look at the refresh
            # token at all — no verdict on the credential.
            logger.info("Bambu Cloud token refresh could not reach Bambu: HTTP %s", response.status_code)
            self.last_refresh_failure = RENEW_UNREACHABLE
            return False
        if response.status_code != 200:
            logger.info("Bambu Cloud token refresh rejected: HTTP %s", response.status_code)
            return False
        try:
            data = response.json()
        except ValueError:
            logger.info("Bambu Cloud token refresh returned a non-JSON body")
            self.last_refresh_failure = RENEW_UNREACHABLE
            return False
        new_access = data.get("accessToken") if isinstance(data, dict) else None
        if not new_access:
            logger.info("Bambu Cloud token refresh answered 200 without accessToken — ignoring")
            return False
        self.access_token = new_access
        self.refresh_token = data.get("refreshToken") or self.refresh_token
        self.token_expiry = None
        # The new credential may expire again someday — re-arm the
        # once-per-instance failure latch, and drop the old token's cached
        # "invalid" verdict so status checks see the fresh state.
        self._auth_failure_reported = False
        if old_access:
            invalidate_validation_cache(old_access)
        logger.info("Bambu Cloud access token refreshed")
        return True

    def logout(self):
        """Clear authentication state."""
        self.access_token = None
        self.refresh_token = None
        self.token_expiry = None

    async def get_user_profile(self) -> dict:
        """Get user profile information."""
        if not self.is_authenticated:
            raise BambuCloudAuthError("Not authenticated")

        response = await self._send(
            lambda: self._client.get(
                f"{self.base_url}/v1/design-user-service/my/preference", headers=self._get_headers()
            )
        )
        if response.status_code == 200:
            return _cloud_json(response)

        # ``status_code`` is the caller's licence to judge the token (a pasted
        # token Bambu answers 401/403 to is invalid). A Cloudflare challenge or
        # any other body that is not Bambu's JSON is no such verdict.
        body = (getattr(response, "text", "") or "").strip()
        if _detect_cloudflare_challenge(response):
            _raise_unreachable(response)
        if body:
            try:
                response.json()
            except Exception as exc:
                _raise_unreachable(response, exc)
        raise BambuCloudError(f"Failed to get profile: {response.status_code}", status_code=response.status_code)

    async def get_slicer_settings(self, version: str = _SLICER_API_VERSION) -> dict:
        """
        Get all slicer settings (filament, printer, process presets).

        Args:
            version: Slicer version string
        """
        if not self.is_authenticated:
            raise BambuCloudAuthError("Not authenticated")

        response = await self._send(
            lambda: self._client.get(
                f"{self.base_url}/v1/iot-service/api/slicer/setting",
                headers=self._get_headers(),
                params={"version": version},
            )
        )
        if response.status_code == 200:
            listing = _cloud_json(response)
            # Bambu uses null for an empty category or tier. Repair only this
            # listing shape, leaving settings details and other fields intact.
            if isinstance(listing, dict):
                for preset_type in ("filament", "printer", "print"):
                    section = listing.get(preset_type, {})
                    if section is None:
                        listing[preset_type] = {"private": [], "public": []}
                    elif isinstance(section, dict):
                        for tier in ("private", "public"):
                            if section.get(tier, []) is None:
                                section[tier] = []
            return listing

        raise BambuCloudError(f"Failed to get settings: {response.status_code}", status_code=response.status_code)

    async def get_setting_detail(self, setting_id: str) -> dict:
        """Get detailed information for a specific setting/preset."""
        if not self.is_authenticated:
            raise BambuCloudAuthError("Not authenticated")

        response = await self._send(
            lambda: self._client.get(
                f"{self.base_url}/v1/iot-service/api/slicer/setting/{setting_id}",
                headers=self._get_headers(),
                params={"version": _SLICER_API_VERSION},
            )
        )
        if response.status_code == 200:
            return _cloud_json(response)

        # Include body so a future contract change is self-diagnostic from logs.
        body = (response.text or "")[:200]
        raise BambuCloudError(
            f"Failed to get setting detail: {response.status_code} {body}",
            status_code=response.status_code,
        )

    async def create_setting(
        self, preset_type: str, name: str, base_id: str, setting: dict, version: str = "2.0.0.0"
    ) -> dict:
        """
        Create a new slicer preset/setting.

        Args:
            preset_type: Type of preset - "filament", "print", or "printer"
            name: Display name for the preset
            base_id: Base preset ID to inherit from (e.g., "GFSA00")
            setting: Dict of setting key-value pairs (only modified values from base)
            version: Version string for the preset (default: "2.0.0.0")

        Returns:
            Created preset data including the new setting_id
        """
        if not self.is_authenticated:
            raise BambuCloudAuthError("Not authenticated")

        # Add timestamp if not present
        setting = {"updated_time": str(int(time.time())), **setting}

        payload = {
            "type": preset_type,
            "name": name,
            "version": version,
            "base_id": base_id,
            "setting": studio_setting_strings(setting),
        }

        response = await self._send(
            lambda: self._client.post(
                f"{self.base_url}/v1/iot-service/api/slicer/setting", headers=self._get_headers(), json=payload
            )
        )
        if response.status_code in (200, 201):
            return _cloud_json(response)

        raise BambuCloudError(
            f"Failed to create setting: {_refusal_text(response, 'create')}", status_code=response.status_code
        )

    async def update_setting(self, setting_id: str, name: str | None = None, setting: dict | None = None) -> dict:
        """
        Update an existing slicer preset/setting.

        Note: like upstream, BamDude does not update a preset in place. Instead, we:
        1. Fetch the current setting metadata (type, base_id, version)
        2. Use the provided settings as the new complete settings (NOT merged)
        3. Delete the old setting first (to avoid name conflicts)
        4. Create a new setting via POST, which gets a new setting_id

        Args:
            setting_id: ID of the preset to update
            name: New display name (optional)
            setting: Dict of setting key-value pairs - this REPLACES the old settings entirely

        Returns:
            Updated preset data with new setting_id and the name it was saved under

        Raises:
            BambuCloudUpdateFailed: the new copy was refused; the old preset is
                created again from what was read, under yet another id. Or the
                copy's fate is unknown and could not be read from the list.
        """
        if not self.is_authenticated:
            raise BambuCloudAuthError("Not authenticated")

        # Fetch current setting to get metadata (type, base_id, version)
        current = await self.get_setting_detail(setting_id)
        preset_type = current.get("type", "filament")
        try:
            return await self._replace_setting(setting_id, name, setting, current, preset_type)
        except BambuCloudUpdateFailed as failed:
            failed.preset_type = preset_type
            raise

    async def _replace_setting(
        self, setting_id: str, name: str | None, setting: dict | None, current: dict, preset_type: str
    ) -> dict:
        """``update_setting`` from the read detail on: the old preset deleted, its copy posted."""
        # Use provided settings directly (complete replacement, not merge)
        # This allows the frontend to edit the full settings JSON
        if setting is not None:
            updated_setting = setting.copy()
        else:
            updated_setting = current.get("setting", {}).copy()

        # Extract name from settings_id field in the JSON, or use provided name, or fall back to current
        # The settings_id field contains the name in quotes, e.g., '"My Preset Name"'
        settings_id_key = {
            "filament": "filament_settings_id",
            "print": "print_settings_id",
            "printer": "printer_settings_id",
        }.get(preset_type, "filament_settings_id")

        # A preset file holds it as a list, ["My Preset Name"].
        settings_id_value = updated_setting.get(settings_id_key)
        if isinstance(settings_id_value, list):
            settings_id_value = next((entry for entry in settings_id_value if entry), None)
        settings_id_value = str(settings_id_value) if settings_id_value else ""
        if settings_id_value:
            # Remove surrounding quotes if present (e.g., '"foo"' -> 'foo')
            updated_name = settings_id_value.strip('"')
        elif name is not None:
            updated_name = name
        else:
            updated_name = current.get("name", "Untitled")

        # Update the timestamp
        updated_setting["updated_time"] = str(int(time.time()))

        # Ensure settings_id field matches the name
        updated_setting[settings_id_key] = f'"{updated_name}"'

        # The type's own presets before anything changes. A copy whose answer is lost is the
        # preset of its name this list did not have, never one that held the name already;
        # and a rename onto a name another of them holds is refused here, before the delete.
        known = await self._presets_before_edit(preset_type)
        if known is not None and any(name == updated_name and sid != setting_id for sid, name in known):
            raise BambuCloudNameTaken(f'A preset named "{updated_name}" exists already – choose another name.')
        known_ids = None if known is None else frozenset(sid for sid, _name in known)

        # Delete the old setting FIRST to avoid name conflicts
        await self.delete_setting(setting_id)

        # Create new setting via POST
        payload = {
            "type": preset_type,
            "name": updated_name,
            "version": current.get("version", "2.0.0.0"),
            "base_id": current.get("base_id", ""),
            "setting": studio_setting_strings(updated_setting),
        }
        try:
            data = await self._post_setting(payload)
        except BambuCloudError as exc:
            if not _is_refusal(exc):
                # No verdict (no connection, a 5xx, no JSON): the copy may be stored
                # all the same. The list says, before anything is posted again.
                saved = await self._listed_or_unconfirmed(preset_type, updated_name, exc, known_ids)
                if saved is not None:
                    return {"setting_id": saved, "name": updated_name}
            await self._raise_after_restoring(exc, current, preset_type, known_ids)
        if not cloud_setting_id(data):
            # A 200 that names no id: the copy is found by its name, or the edit is unconfirmed.
            saved = await self._listed_or_unconfirmed(preset_type, updated_name, None, known_ids)
            if saved is None:
                raise BambuCloudUpdateFailed(_NO_ID_UNCONFIRMED, restored_setting_id=None)
            data["setting_id"] = saved
        # The name the copy was saved under, for the callers that store it beside its id.
        data.setdefault("name", updated_name)
        return data

    async def _raise_after_restoring(
        self, exc: BambuCloudError, current: dict, preset_type: str, known: frozenset[str] | None
    ) -> NoReturn:
        """The old preset is deleted and its copy not saved: it is created again from what was read
        before, so a refused edit does not lose the preset (upstream #3930); it comes back under a new id."""
        restored = await self._restore_setting(current, preset_type, known)
        if restored:
            raise BambuCloudUpdateFailed(
                f"Failed to update setting: {exc}. The previous version was restored.",
                restored_setting_id=restored,
                status_code=exc.status_code,
            ) from exc
        raise BambuCloudUpdateFailed(
            f"Failed to update setting: {exc}. The previous version could not be restored.",
            restored_setting_id=None,
            status_code=exc.status_code,
        ) from exc

    async def _listed_or_unconfirmed(
        self, preset_type: str, name: str, cause: BambuCloudError | None, known: frozenset[str] | None
    ) -> str | None:
        """The id the copy just posted is listed under; None when it is not listed, read twice.

        Only a preset ``name`` the list before the edit (``known``) did not have is the copy: one
        that held the name already is another preset. Raises ``BambuCloudUpdateFailed`` (nothing
        restored) when the list cannot be read, names two new presets of that name, or there is
        no list from before the edit to tell them apart.
        """
        if known is None:
            logger.error("Could not find out whether cloud preset %r was saved: no list from before the edit", name)
            _raise_unconfirmed(cause)
        try:
            return await self._new_setting_listed(preset_type, name, known)
        except BambuCloudError as exc:
            logger.error("Could not find out whether cloud preset %r was saved: %s", name, exc)
            _raise_unconfirmed(cause, exc)

    async def has_own_setting(self, preset_type: str, setting_id: str) -> bool:
        """Whether this account's own presets of ``preset_type`` list ``setting_id``.

        Raises ``BambuCloudError`` when the list cannot be read.
        """
        return any(sid == setting_id for sid, _name in await self._private_settings(preset_type))

    async def _presets_before_edit(self, preset_type: str) -> list[tuple[str, str]] | None:
        """This account's own presets of ``preset_type`` before an edit; None when the list cannot be read.

        A sign-in failure is raised: nothing has changed yet, and nothing can.
        """
        try:
            return await self._private_settings(preset_type)
        except BambuCloudAuthError:
            raise
        except BambuCloudError as exc:
            logger.warning("Could not read the cloud %s presets before an edit: %s", preset_type, exc)
            return None

    async def _private_settings(self, preset_type: str) -> list[tuple[str, str]]:
        """This account's own presets of ``preset_type`` as (id, name). Raises ``BambuCloudError`` when unreadable."""
        listing = await self.get_slicer_settings()
        section = listing.get(preset_type) if isinstance(listing, dict) else None
        private = (section.get("private") if isinstance(section, dict) else None) or []
        return [
            (str(row.get("setting_id") or row.get("id")), row.get("name"))
            for row in private
            if isinstance(row, dict) and (row.get("setting_id") or row.get("id"))
        ]

    async def _new_setting_listed(self, preset_type: str, name: str, known: frozenset[str]) -> str | None:
        """``_new_setting_named``, read a second time after a pause when the first read does not list it.

        Bambu's list may lag behind a preset it has just saved. Raises ``BambuCloudError`` as that does.
        """
        saved = await self._new_setting_named(preset_type, name, known)
        if saved is None:
            await asyncio.sleep(_LIST_LAG_SECONDS)
            saved = await self._new_setting_named(preset_type, name, known)
        return saved

    async def _new_setting_named(self, preset_type: str, name: str, known: frozenset[str]) -> str | None:
        """The id of this account's own preset ``name`` that ``known`` did not have; None when it has none.

        Raises ``BambuCloudError`` when the list cannot be read, or names two such presets.
        """
        ids = [sid for sid, listed in await self._private_settings(preset_type) if listed == name and sid not in known]
        if len(ids) > 1:
            raise BambuCloudError(f"Bambu Cloud lists {len(ids)} presets named {name!r}")
        return ids[0] if ids else None

    async def _post_setting(self, payload: dict) -> dict:
        """POST one preset: Bambu's answer (with the new ``setting_id``), or a BambuCloudError in Bambu's words."""
        response = await self._send(
            lambda: self._client.post(
                f"{self.base_url}/v1/iot-service/api/slicer/setting", headers=self._get_headers(), json=payload
            )
        )
        if response.status_code in (200, 201):
            data = _cloud_json(response)
            return data if isinstance(data, dict) else {}
        raise BambuCloudError(_refusal_text(response, "save"), status_code=response.status_code)

    async def _restore_setting(self, current: dict, preset_type: str, known: frozenset[str] | None) -> str | None:
        """Create a deleted preset again from its detail as it was read; its new id, or None.

        An answer that names no id is read from the list: the preset of its name the list before
        the edit (``known``) did not have. With no such list nothing proves which it is: None.
        """
        payload = {
            "type": preset_type,
            "name": current.get("name", "Untitled"),
            "version": current.get("version", "2.0.0.0"),
            "base_id": current.get("base_id", ""),
            "setting": studio_setting_strings(current.get("setting") or {}),
        }
        try:
            data = await self._post_setting(payload)
        except BambuCloudError as exc:
            if _is_refusal(exc):
                logger.error("Restoring cloud preset %r after a refused edit failed: %s", payload["name"], exc)
                return None
            data = {}
        restored = cloud_setting_id(data)
        if restored:
            return restored
        # No verdict, or no id in the answer: the restored preset is found by its name.
        if known is None:
            logger.error(
                "Could not find out whether cloud preset %r was restored: no list from before", payload["name"]
            )
            return None
        try:
            return await self._new_setting_listed(preset_type, payload["name"], known)
        except BambuCloudError as exc:
            logger.error("Could not find out whether cloud preset %r was restored: %s", payload["name"], exc)
            return None

    async def delete_setting(self, setting_id: str) -> dict:
        """
        Delete a slicer preset/setting.

        Args:
            setting_id: ID of the preset to delete

        Returns:
            Deletion confirmation
        """
        if not self.is_authenticated:
            raise BambuCloudAuthError("Not authenticated")

        response = await self._send(
            lambda: self._client.delete(
                f"{self.base_url}/v1/iot-service/api/slicer/setting/{setting_id}",
                headers=self._get_headers(),
                params={"version": _SLICER_API_VERSION},
            )
        )
        if response.status_code in (200, 204):
            return {"success": True, "message": "Setting deleted"}

        raise BambuCloudError(
            f"Failed to delete setting: {_refusal_text(response, 'delete')}", status_code=response.status_code
        )

    async def get_devices(self) -> dict:
        """Get list of bound devices."""
        if not self.is_authenticated:
            raise BambuCloudAuthError("Not authenticated")

        response = await self._send(
            lambda: self._client.get(f"{self.base_url}/v1/iot-service/api/user/bind", headers=self._get_headers())
        )
        if response.status_code == 200:
            return _cloud_json(response)

        raise BambuCloudError(f"Failed to get devices: {response.status_code}", status_code=response.status_code)

    async def get_firmware_version(self, device_id: str) -> dict:
        """
        Get firmware version info for a device.

        Returns dict with:
        - current_version: Installed firmware version
        - latest_version: Latest available firmware version
        - update_available: Boolean indicating if update is available
        - release_notes: Release notes for latest version
        """
        if not self.is_authenticated:
            raise BambuCloudAuthError("Not authenticated")

        response = await self._send(
            lambda: self._client.get(
                f"{self.base_url}/v1/iot-service/api/user/device/version",
                headers=self._get_headers(),
                params={"device_id": device_id},
            )
        )
        if response.status_code == 200:
            data = _cloud_json(response)
            # API wraps response in 'data' field
            return data.get("data", data)

        raise BambuCloudError(
            f"Failed to get firmware version: {response.status_code}", status_code=response.status_code
        )

    async def close(self):
        """Close the HTTP client we own. No-op when sharing an app-scoped client."""
        if self._owns_client:
            await self._client.aclose()


# Previously this module exposed a process-wide ``_cloud_service`` singleton
# via ``get_cloud_service()``. That pattern leaked region and token state
# across users (a China-region login would pin the singleton to
# api.bambulab.cn until the next explicit reset), so the singleton has been
# removed. Callers should construct a per-request
# ``BambuCloudService(region=...)`` from the stored region and ``await
# cloud.close()`` it when done. See ``routes.cloud.build_authenticated_cloud``
# for the standard pattern.
