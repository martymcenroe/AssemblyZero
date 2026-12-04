"""Wrapper module for Gemini adversarial invocation logic.

Issue #352: Multi-Model Adversarial Testing Node (Gemini vs Claude)

Encapsulates adversarial-specific invocation (system prompt, no-mock constraint,
model check) while delegating the call to the sanctioned transport:
``get_provider`` on the run profile's ``impl.adversarial`` seat (#3563),
``gemini:3.1-pro`` by default, which is ``agy`` over stdin per ADR 0220.

#2926: until 2026-09-24 the client "discovered" its provider through four
module names that did not exist and fell through to Google's REST SDK, which
read a stale API key from the environment; every run from 2026-07-31 was
refused and the node skipped itself. ADR 0237 removed that path for good:
there is no discovery, no SDK and no key, and the provider is the one every
other Gemini caller in this repository uses, or one the caller injects.
"""

import logging
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from assemblyzero.core.errors import (
    RateLimitError,
    TimeoutError_ as TypedTimeoutError,
    classify_agy_error,
)
from assemblyzero.core.text_sanitizer import strip_emoji

from assemblyzero.workflows.testing.adversarial_prompts import (
    build_adversarial_analysis_prompt,
    build_adversarial_system_prompt,
)
from assemblyzero.workflows.testing.knowledge.adversarial_patterns import (
    get_adversarial_patterns,
)

logger = logging.getLogger(__name__)


# Issue #546: GeminiQuotaExhaustedError and GeminiTimeoutError are now
# aliases for the unified error hierarchy.  Kept as names for backward
# compatibility with existing except-clauses in callers.
GeminiQuotaExhaustedError = RateLimitError
GeminiTimeoutError = TypedTimeoutError


class GeminiModelDowngradeError(Exception):
    """Raised when the reply did not come from an allowed Gemini model."""

    pass


class GeminiEmptyResponseError(Exception):
    """Raised when the transport reports success with no text (#3808)."""


class ForbiddenModelError(Exception):
    """Raised when the model this call would REQUEST is not permitted.

    Distinct from GeminiModelDowngradeError, which is about what came back.
    Both checks are needed and neither substitutes for the other: a call can
    request a forbidden model and a call can be answered by one.
    """


#: #2286 named a tier alias instead of a dated identifier, so `MODEL_MAP`
#: supersession notes and `FORBIDDEN_MODELS` both reach this path. #2926 made
#: the node hand ``gemini:<alias>`` to ``get_provider``. #3563: the spec is the
#: run profile's `impl.adversarial` seat (``gemini:3.1-pro`` in `gemini.toml`
#: and `claude.toml` alike), and its model half is the alias checked below, so
#: the request that is validated and the request that is sent cannot differ.
SEAT = "impl.adversarial"


def _seat_spec() -> str:
    from assemblyzero.core.seats import resolve_active

    return resolve_active(SEAT).spec


def resolve_adversarial_model(spec: str | None = None) -> str:
    """The model this call will request, resolved and checked.

    ``spec`` is the seat's provider spec; ``None`` resolves the seat under the
    active profile. Only a ``gemini:`` spec is checked here; every other
    provider was checked against FORBIDDEN_MODELS when the profile loaded.

    Two things the old call site did not do. The alias goes through the same
    map every other Gemini caller uses, so a retired preview remaps rather than
    404s. And the result is checked against FORBIDDEN_MODELS *before* the
    request, where the existing `verify_model_is_pro` only inspects the reply.

    Raises:
        ForbiddenModelError: if the resolved identifier is forbidden.
    """
    from assemblyzero.core.config import FORBIDDEN_MODELS
    from assemblyzero.core.llm_provider import GeminiProvider
    from assemblyzero.core.seats import ProfileError, check_spec

    spec = spec or _seat_spec()
    provider_name, _, model = spec.partition(":")
    if provider_name.strip().lower() != "gemini":
        try:
            return check_spec(spec, SEAT)[1]
        except ProfileError as exc:
            raise ForbiddenModelError(str(exc)) from exc

    alias = model.strip().lower()
    model_id = GeminiProvider.MODEL_MAP.get(alias)
    if model_id is None:
        valid = ", ".join(sorted(GeminiProvider.MODEL_MAP))
        raise ForbiddenModelError(
            f"Adversarial model alias {alias!r} is not in the selection map. "
            f"Valid aliases: {valid}"
        )

    # Exact match, then family. FORBIDDEN_MODELS carries both specific ids
    # ("gemini-3-pro") and family names ("gemini-flash", "gemini-lite"), and a
    # family entry is only meaningful as a substring.
    lowered = model_id.lower()
    for forbidden in FORBIDDEN_MODELS:
        entry = forbidden.lower()
        if lowered == entry or entry in lowered:
            raise ForbiddenModelError(
                f"Adversarial alias {alias!r} resolves to {model_id!r}, which "
                f"is forbidden by FORBIDDEN_MODELS entry {forbidden!r}"
            )

    # The two ends of one call must agree (#2374): this request check and
    # `verify_model_is_pro` below both accept the ids in AGY_GEMINI_MODELS.
    # #4192: that is 3.8 Flash, since agy offers no Pro and Argon is
    # forbidden. The Flash refusal that stood here was agent-written, never
    # the operator's, and after #4178 it stopped adversarial review outright.
    from assemblyzero.core.config import AGY_GEMINI_MODELS

    if lowered not in AGY_GEMINI_MODELS:
        raise ForbiddenModelError(
            f"Adversarial alias {alias!r} resolves to {model_id!r}, which is "
            f"not an allowed Gemini model ({', '.join(sorted(AGY_GEMINI_MODELS))})"
        )
    return model_id


class AdversarialGeminiClient:
    """Wrapper around the project's existing GeminiProvider for adversarial test generation.

    This module encapsulates the adversarial-specific invocation logic
    (system prompt, no-mock constraint, timeout handling) while delegating
    actual Gemini API communication to the existing provider infrastructure.
    """

    def __init__(
        self,
        provider: Any | None = None,
        spec: str | None = None,
        effort: str | None = None,
    ) -> None:
        """Wrap ``provider``, or build the sanctioned one.

        Args:
            provider: An ``LLMProvider`` (the sanctioned shape), or a callable
                ``(system_prompt=..., user_prompt=...) -> (text, metadata)``
                standing in for one in tests. ``None`` builds
                ``get_provider(spec)`` after ``resolve_adversarial_model`` has
                checked it, so a forbidden tier is refused before any
                transport exists.
            spec: The `impl.adversarial` seat's spec; ``None`` resolves the
                seat under the active profile (#3563).
            effort: The seat's effort.

        Raises:
            ForbiddenModelError: if the spec resolves to a forbidden model.
            ValueError: from ``get_provider`` if the spec cannot be built.
        """
        if provider is not None:
            self._provider = provider
            return
        spec = spec or _seat_spec()
        resolve_adversarial_model(spec)
        from assemblyzero.core.llm_provider import get_provider

        self._provider = get_provider(spec, effort=effort)

    def verify_model_is_pro(self, response_metadata: dict) -> bool:
        """Check response metadata to confirm an allowed Gemini model answered.

        The name predates #4192. The allowed models are those in
        ``config.AGY_GEMINI_MODELS`` (3.8 Flash), the same set the request
        check uses, plus a Pro id, which agy no longer offers. A forbidden
        model, Argon among them, never passes.

        Args:
            response_metadata: Dictionary containing model info from the API response.

        Returns:
            True if an allowed model is confirmed.

        Raises:
            GeminiModelDowngradeError: If the model is forbidden, unrecognised,
                or no model info is present.
        """
        from assemblyzero.core.config import AGY_GEMINI_MODELS, FORBIDDEN_MODELS

        model_name = response_metadata.get("model", "")

        if not model_name:
            raise GeminiModelDowngradeError(
                "No model information in response metadata"
            )

        model_lower = model_name.lower()

        if any(entry.lower() in model_lower for entry in FORBIDDEN_MODELS):
            raise GeminiModelDowngradeError(
                f"The reply names {model_name!r}, which is forbidden"
            )

        if model_lower in AGY_GEMINI_MODELS or "pro" in model_lower:
            logger.info("Gemini model confirmed: %s", model_name)
            return True

        # #3808: an unrecognised model is not confirmed. It used to warn and
        # pass, so an unverified model's review counted.
        raise GeminiModelDowngradeError(
            f"The reply names {model_name!r}, which is not an allowed Gemini "
            f"model"
        )

    def generate_adversarial_tests(
        self,
        implementation_code: str,
        lld_content: str,
        existing_tests: str,
        adversarial_patterns: list[str] | None = None,
        timeout: int = 120,
    ) -> str:
        """Invoke Gemini Pro for adversarial test generation.

        Builds the adversarial prompt, delegates to the underlying provider,
        and applies model-downgrade detection.

        Args:
            implementation_code: Source code of the implementation under test.
            lld_content: LLD markdown content.
            existing_tests: Existing test code for deduplication.
            adversarial_patterns: Optional list of patterns. Uses defaults if None.
            timeout: Maximum seconds to wait for response.

        Returns:
            Raw JSON string response from Gemini.

        Raises:
            GeminiQuotaExhaustedError: If 429 or quota message detected.
            GeminiModelDowngradeError: If the reply is not from a Pro model.
            GeminiTimeoutError: If response exceeds timeout, or any other
                transport failure, with its original type named.
            GeminiEmptyResponseError: If the transport succeeded with no text.
        """
        if adversarial_patterns is None:
            adversarial_patterns = get_adversarial_patterns()

        system_prompt = build_adversarial_system_prompt()
        user_prompt = build_adversarial_analysis_prompt(
            implementation_code=implementation_code,
            lld_content=lld_content,
            existing_tests=existing_tests,
            adversarial_patterns=adversarial_patterns,
        )

        logger.info(
            "Invoking Gemini Pro for adversarial analysis (timeout=%ds)", timeout
        )

        try:
            raw_response, metadata = self._invoke_provider(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                timeout=timeout,
            )
        except (GeminiQuotaExhaustedError, GeminiTimeoutError, GeminiEmptyResponseError):
            # #2926: already typed by the sanctioned path, with the transport's
            # own message. Re-wrapping below would rename a reported failure
            # to "exceeded {timeout}s timeout", which is the misreading that
            # hid a dead API key for two months.
            raise
        except TimeoutError as e:
            raise GeminiTimeoutError(
                f"Gemini API response exceeded {timeout}s timeout",
                provider="gemini",
            ) from e
        except TypeError:
            raise  # Unsupported provider type — propagate as-is
        except PydanticValidationError:
            # A validation error is raised locally, before anything is sent, so
            # it can only mean this repo built the request wrong. Classifying it
            # below would rename it to a timeout with `status=None` -- and both
            # consumers treat a timeout as "Gemini was unavailable": the
            # integration test skips, and the adversarial node records a benign
            # skip reason and proceeds. That is a false all-clear, and it hid
            # #2281 (an invalid `timeout` kwarg) through every roll that ran
            # this node. Propagate as-is, like the TypeError above (#2282).
            raise
        except Exception as e:
            # Issue #546: Classify through the typed error hierarchy. #3808:
            # the original type is logged at ERROR and carried in the message,
            # so an unexpected exception is never read as a plain timeout; the
            # node halts on either class (#3725).
            logger.error(
                "Gemini adversarial call raised %s: %s", type(e).__name__, e
            )
            classified = classify_agy_error(e)
            if isinstance(classified, RateLimitError):
                raise GeminiQuotaExhaustedError(
                    f"Gemini quota exhausted ({type(e).__name__}): {e}",
                    provider="gemini",
                ) from e
            raise GeminiTimeoutError(
                f"Gemini API error ({type(e).__name__}, "
                f"status={classified.status_code}): {e}",
                provider="gemini",
            ) from e

        # Check for quota exhaustion in structured response metadata (#3310:
        # never scan a successful analysis body for words like "quota" or
        # "429", which appear legitimately whenever the code under review
        # deals with rate limits or HTTP errors).
        if self._is_quota_error(raw_response, metadata):
            status = metadata.get("status_code")
            detail = f"HTTP {status}" if status else "rate limited"
            raise GeminiQuotaExhaustedError(
                f"Gemini API quota exhausted ({detail})"
            )

        # Verify model is Pro (not silently downgraded to Flash)
        self.verify_model_is_pro(metadata)

        logger.info(
            "Gemini adversarial analysis received (%d chars)", len(raw_response)
        )
        return raw_response

    def _invoke_provider(
        self,
        system_prompt: str,
        user_prompt: str,
        timeout: int,
    ) -> tuple[str, dict]:
        """Invoke the underlying provider and return (response_text, metadata).

        Two shapes, and only two (#2926, ADR 0237): an injected provider, or
        the ``get_provider`` seat. The SDK strategies that used to sit here
        were the failed path and no longer exist.

        Returns:
            Tuple of (raw_response_text, response_metadata_dict).

        Raises:
            GeminiQuotaExhaustedError: the transport reported a rate limit.
            GeminiTimeoutError: the transport reported any other failure. The
                message carries the transport's own error text and status,
                so a credential failure reads as one rather than as a timeout.
        """
        provider = self._provider
        from assemblyzero.core.llm_provider import LLMProvider

        # The sanctioned shape: an LLMProvider, which for a gemini: spec is
        # GeminiClient over agy (ADR 0220), with its own retries and rotation.
        if isinstance(provider, LLMProvider):
            result = provider.invoke(
                system_prompt=system_prompt,
                content=user_prompt,
                timeout_seconds=timeout,
            )
            if not result.success:
                if result.rate_limited or is_quota_error_text(result.error_message):
                    raise GeminiQuotaExhaustedError(
                        f"Gemini quota exhausted: {result.error_message}",
                        provider="gemini",
                    )
                raise GeminiTimeoutError(
                    f"Gemini API error (status={result.status_code}): "
                    f"{result.error_message}",
                    provider="gemini",
                )
            # Issue #527: Strip emojis from Gemini response
            text = strip_emoji(result.response or "")
            if not text.strip():
                # #3808: success with nothing in it is not a review.
                raise GeminiEmptyResponseError(
                    f"Gemini reported success with an empty response "
                    f"(model {result.model_used or 'unknown'})"
                )
            return text, {"model": result.model_used}

        # A plain callable, standing in for the transport in tests.
        if callable(provider):
            result = provider(system_prompt=system_prompt, user_prompt=user_prompt)
            if isinstance(result, tuple):
                return result[0], result[1]
            return str(result), {"model": "unknown"}

        raise TypeError(
            f"Unsupported Gemini provider type: {type(provider).__name__}. "
            "Provider must be an LLMProvider or a callable."
        )

    def _is_quota_error(self, response: str | None, metadata: dict) -> bool:
        """Check if structured response metadata indicates quota exhaustion.

        #3310: Inspects transport metadata only (``status_code == 429`` or
        ``rate_limited=True``). Never scans successful analysis text for
        quota vocabulary, because adversarial analyses of rate-limit code
        legitimately discuss ``quota``, ``rate limit``, and ``429``.
        Unparsed error text is checked on the error/parse-failure path via
        :func:`is_quota_error_text`.

        Args:
            response: Raw response text (unused on the success path).
            metadata: Response metadata.

        Returns:
            True if metadata reports quota exhaustion.
        """
        return (
            metadata.get("status_code") == 429
            or metadata.get("rate_limited") is True
        )


def is_quota_error_text(text: str | None) -> bool:
    """Check an error message or unparsed response for quota-exhaustion text.

    #3310: Used ONLY on error paths (failed transport calls or responses that
    failed to parse as the expected adversarial JSON schema), never on a
    successful analysis payload.

    Args:
        text: Transport error message or malformed raw response.

    Returns:
        True if *text* contains an explicit quota or HTTP 429 error indicator.
    """
    if not text:
        return False

    lowered = text.lower()
    phrase_indicators = (
        "resource_exhausted",
        "resource exhausted",
        "rate limit",
        "quota",
    )
    if any(indicator in lowered for indicator in phrase_indicators):
        return True

    # Anchor HTTP 429 to standalone token boundaries so unrelated numbers
    # like line 1429 or issue #4290 do not match.
    tokens = []
    current: list[str] = []
    for ch in lowered:
        if ch.isalnum():
            current.append(ch)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    return "429" in tokens
