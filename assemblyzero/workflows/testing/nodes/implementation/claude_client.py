"""Claude API client for code generation.

Uses the unified provider gate (get_provider) for all LLM calls.
Issue #783: no direct CLI/SDK fallback; #2864: no paid API path at all.
"""

import os
import sys
import threading
import time

from assemblyzero.core.llm_provider import get_provider
from assemblyzero.core.seats import resolve_active
from assemblyzero.workflows.testing.adversarial_gemini import ForbiddenModelError

from .routing import CODE_SEAT


# Issue #321: Timeout constants
# Issue #373: Increased from 300s — large test file prompts need more time
CLI_TIMEOUT = 600  # 10 minutes base (historical; no longer the floor)

# #2026: what a file generation gets at minimum, and at most. The floor is what
# matters: generation time tracks the RESPONSE, and a compact prompt can ask for
# a very large file. The costs are asymmetric — an over-long timeout waits out
# one slow call, while an under-long one kills the stage and stalls the arc.
#
# #2405: the floor was CLI_TIMEOUT (600) and boostgauge #1 died against it five
# times, four of them reading "timed out after 602s". That 602 is the whole
# story of why this moved. The scaling below grants one second per 1000
# characters, so a 2.5 KB fix-loop prompt bought two seconds over the floor;
# reaching the 1200 cap from a 600 floor needs a 600,000-character prompt, which
# nothing here produces. The cap had therefore never once bound, and the floor
# had silently been the entire timeout since #373 introduced the scaling. The
# floor now starts where the cap was, and both are environment-overridable so
# that the next time the distribution outgrows a constant, the remedy is a
# variable rather than a merge.
#
# #2843: at 1200 this "backstop for silence" killed two calls in one green
# iteration of boostgauge run 15 that were still streaming (1,674 and 1,804
# events), each costing the twenty minutes spent plus a whole-file
# regeneration. The idle timeout is the guard against a dead call; a call
# still producing output is not stuck, and the wall clock protects nothing
# the cost budget does not. An hour is the outer bound for one file.
FILE_TIMEOUT_FLOOR = 3600
FILE_TIMEOUT_CAP = 3600

#: Override names. Values are whole seconds. An unset (or empty) variable is
#: the default. An unparseable or non-positive value raises, naming the
#: variable (#3585): it used to fall back to the default with a stdout line,
#: so a typo ran the call on a limit nobody chose.
ENV_TIMEOUT_FLOOR = "AZ_FILE_TIMEOUT_FLOOR"
ENV_TIMEOUT_CAP = "AZ_FILE_TIMEOUT_CAP"


def _env_seconds(name: str, default: int) -> int:
    """Read a positive whole-second count from the environment.

    Unset is the default. A value that is not a positive whole number is an
    ERROR line naming the variable and the value, then ValueError.
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        message = f"{name}={raw!r} is not an integer number of seconds"
        print(f"ERROR [TIMEOUT] {message}", file=sys.stderr, flush=True)
        raise ValueError(message) from None
    if value <= 0:
        message = f"{name}={value} is not positive; give a whole number of seconds above 0"
        print(f"ERROR [TIMEOUT] {message}", file=sys.stderr, flush=True)
        raise ValueError(message)
    return value


class ProgressReporter:
    """Print elapsed time periodically during long operations.

    Issue #267: Prevents the workflow from appearing frozen during
    long Claude API calls. Prints every `interval` seconds.

    Usage:
        with ProgressReporter("Calling Claude", interval=15):
            response = call_claude_for_file(prompt)
    """

    def __init__(self, label: str = "Waiting", interval: int = 15):
        self.label = label
        self.interval = interval
        self._start: float = 0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self):
        self._start = time.monotonic()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2)
        elapsed = int(time.monotonic() - self._start)
        status = "done" if not exc[0] else "error"
        print(f"        {self.label}... {status} ({elapsed}s)")
        return False

    def _run(self):
        while not self._stop_event.is_set():
            self._stop_event.wait(self.interval)
            if not self._stop_event.is_set():
                elapsed = int(time.monotonic() - self._start)
                print(f"        {self.label}... ({elapsed}s)", flush=True)


class ImplementationError(Exception):
    """Raised when implementation fails mechanically.

    Constructing one is the point of failure: N4 builds it only to raise it,
    where it cannot produce a file. So the constructor writes the ERROR line,
    naming the file and the reason, to stderr there (standard 0034, property
    1), whoever catches it. The runner (``tools/run_implement_from_lld.py``
    ``main``) alerts the operator on it and exits 1.
    """
    def __init__(self, filepath: str, reason: str, response_preview: str | None = None):
        self.filepath = filepath
        self.reason = reason
        self.response_preview = response_preview
        super().__init__(f"FATAL: Failed to implement {filepath}: {reason}")
        print(f"ERROR [N4] {self}", file=sys.stderr, flush=True)



def compute_dynamic_timeout(prompt: str) -> int:
    """Compute timeout based on prompt size.

    Issue #373: Larger prompts need more time for Claude to generate
    correspondingly large responses. Scale linearly with a floor and cap.

    #2026: that premise only ever held one way round. Generation time tracks the
    RESPONSE, and prompt size does not predict it — a compact spec can ask for a
    very large file. boostgauge #1 died on `skins/stingray.py`, a big renderer
    described in about 1.5 KB: it computed 301s, the old floor, and every one of
    15 attempts hit the same deterministic wall for 11m28s before the stage gave
    up and stalled the arc at phase 3 of 6.

    So the floor now carries the weight and the scaling is left as a bonus for
    genuinely large prompts. A too-long timeout costs waiting on one slow call;
    a too-short one costs the stage.

    #2405: this is now the outer wall-clock backstop, not the operative limit.
    A call is killed for going quiet (see the idle timeout in
    ``ClaudeCLIProvider.invoke``), and reaching this value at all means the
    process stayed silent for the whole window. The floor and cap are
    environment-overridable via ``AZ_FILE_TIMEOUT_FLOOR`` / ``AZ_FILE_TIMEOUT_CAP``.

    That also retires the "bonus for genuinely large prompts" above: the floor
    now starts at the cap, so the scaling term can no longer change the result.
    It was never doing the work anyway. The prompt that killed boostgauge #1 was
    about 2.5 KB, which bought two seconds, and the run's log records the limit
    as 602s for exactly that reason.

    Args:
        prompt: The prompt string.

    Returns:
        Timeout in seconds (floor–cap range, both overridable).
    """
    floor = _env_seconds(ENV_TIMEOUT_FLOOR, FILE_TIMEOUT_FLOOR)
    # A cap below the floor would silently undo an operator's floor override,
    # which is the opposite of what they reached for the variable to do.
    cap = max(_env_seconds(ENV_TIMEOUT_CAP, FILE_TIMEOUT_CAP), floor)

    # Add 1 second per 1000 characters of prompt
    scaled = floor + len(prompt) // 1000
    return min(scaled, cap)


def build_system_prompt(file_path: str) -> str:
    """Build a file-type-aware system prompt for Claude.

    Issue #447: Adjusts the language tag and framing based on file type.
    """
    from assemblyzero.utils.file_type import get_file_type_info

    info = get_file_type_info(file_path)
    tag = info["language_tag"]
    descriptor = info["content_descriptor"]

    if tag:
        block_instruction = f"Just the {descriptor} in a ```{tag} block"
    else:
        block_instruction = f"Just the {descriptor} in a fenced code block"

    return f"""You are a file generator. Output ONLY the complete file contents.

RULES:
1. Output a single fenced code block with the complete file contents
2. No explanations before or after the content
3. No summaries
4. No "I've implemented..." statements
5. {block_instruction}

If you output anything other than a fenced code block, the build will fail."""


def call_claude_for_file(
    prompt: str,
    file_path: str = "",
    model: str | None = None,
    system_prompt: str = "",
    timeout_seconds: float | None = None,
    effort: str | None = None,
    seat: str | None = None,
) -> tuple[str, str, bool]:
    """Call the coder seat's model for a single file implementation.

    #3553/#3563: the name is historical. The model is the run profile's
    ``seat`` (``impl.code`` when none is named), resolved under the profile the
    N4/N4c node entered; ``model``, when given, is an explicit provider spec
    (``gemini:3.1-pro``, ``claude:haiku``) and wins over the seat. A bare model
    id with no provider prefix is refused: the coder never falls to Claude by
    default again. ``effort``, when not given, is the seat's.

    Issue #447: Added file_path parameter for file-type-aware system prompt.
    Issue #641: Added model parameter for Haiku routing.
    Issue #643: Added system_prompt parameter. When provided, this stable
    system prompt is used instead of the per-file build_system_prompt().
    For SDK path, it's passed as the ``system=`` kwarg to enable caching.
    #2899: `timeout_seconds`, when given, is the call's ceiling in place of
    the prompt-sized dynamic timeout. The provider gate has no output-token
    knob, so wall-clock is the only bound a caller can put on a generation
    that will not stop -- N4c's ran 3,335 s for nine tests. `effort`, when
    given, rides to the CLI as `--effort` (Issue #773's plumbing, which no
    caller here used): measured on N4c's own prompt, the default effort
    thinks past a fifteen-minute ceiling on Opus and Sonnet alike, and
    `low` returns the tests in ten seconds.

    Returns (response, error, retryable). `retryable` is meaningful only when
    `error` is set: it is the provider's own `LLMCallResult.retryable`, and it
    is False for a model id that is not a provider spec and for any exception
    (#3036: an error nobody classified is not known to be transient). No
    verdict is written into the error's text.
    NO RETRIES - if it fails, it fails.

    Issue #783: Uses unified provider gate (get_provider) instead of
    rolling its own CLI/SDK fallback. There is no paid API behind it (#2864).
    """
    # Issue #373: Dynamic timeout based on prompt size
    timeout = (
        float(timeout_seconds) if timeout_seconds
        else compute_dynamic_timeout(prompt)
    )

    # Issue #643: Use provided stable system prompt, fall back to per-file prompt
    effective_system_prompt = system_prompt or build_system_prompt(file_path)

    # Issue #783: Use the unified provider.
    # An exception from the seat, the gate or the transport is returned as
    # the call's error with a False verdict (this function's contract: the
    # caller halts with ImplementationError, which the runner alerts on),
    # after an ERROR line naming its type, the seat and the file (#3585).
    # #3036: the verdict is the third member, never text in the error.
    try:
        resolved = resolve_active(seat or CODE_SEAT)
        if model:
            if ":" not in model:
                return "", (
                    f"model {model!r} is not a provider spec "
                    "(provider:model); the coder's model is the profile's seat (#3553)"
                ), False
            spec = model
        else:
            spec = resolved.spec
        provider = get_provider(spec, effort=effort if effort is not None else resolved.effort)
        result = provider.invoke(
            system_prompt=effective_system_prompt,
            content=prompt,
            timeout_seconds=timeout,
        )
        if result.success:
            return result.response, "", False
        return "", (result.error_message or "Unknown error"), result.retryable
    except Exception as e:  # noqa: BLE001 - returned as the call's error, after the ERROR line
        print(
            f"ERROR [N4] provider call raised {type(e).__name__} for seat "
            f"{seat or CODE_SEAT}, file {file_path or '(none)'}: {e}",
            file=sys.stderr, flush=True,
        )
        # #3036: no exception is retried -- an error nobody classified is not
        # known to be transient -- and a model the gate fences says so. One
        # handler, not two: a second `except` is a second fail-open site.
        if isinstance(e, ForbiddenModelError):
            return "", f"Provider refused the model: {e}", False
        return "", f"Provider error: {type(e).__name__}: {e}", False
