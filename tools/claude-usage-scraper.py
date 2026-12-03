#!/usr/bin/env python3
"""
Claude Code Usage Scraper

Automates Claude Code's TUI to extract usage quota data that isn't available
via any programmatic API.

Usage:
  poetry run python tools/claude-usage-scraper.py
  poetry run python tools/claude-usage-scraper.py --log /path/to/usage.log

Output:
  JSON to stdout with session, weekly_all, and weekly_sonnet usage percentages.

References:
  - GitHub Issue #8412: https://github.com/anthropics/claude-code/issues/8412
  - GitHub Issue #5621: https://github.com/anthropics/claude-code/issues/5621
"""
import argparse
import json
import queue
import re
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from assemblyzero.core import alert

# pywinpty is Windows-only, and this module must stay IMPORTABLE everywhere even
# when it cannot RUN. Exiting here instead killed any process that imported the
# file -- pytest collecting `tests/tools/` on Linux died with
# `INTERNALERROR ... SystemExit: 1` before a single test executed (#3452).
#
# A guard clause may refuse to run. It must not refuse to import.
try:
    import winpty
except ImportError:  # pragma: no cover - depends on the host OS
    winpty = None


def _require_winpty() -> None:
    """Exit with the original message and status when pywinpty is missing.

    Called from `main()`, so the CLI behaves exactly as before: same JSON on
    stdout, same exit code 1. The only thing that changed is WHEN it happens.
    """
    if winpty is not None:
        return
    msg = "pywinpty not installed. Run: poetry add pywinpty"
    print(json.dumps({
        "status": "error",
        "error": msg,
        "timestamp": datetime.now(UTC).isoformat(),
    }))
    print(f"ERROR: {msg}", file=sys.stderr)
    alert.alert_operator(
        what="initialize Claude Code usage scraper PTY",
        where="tools/claude-usage-scraper.py _require_winpty",
        cause=msg,
        consequence="usage scrape aborted with exit code 1",
    )
    sys.exit(1)

# Compiled regex patterns for parsing
_ANSI_PATTERN = re.compile(r'\x1b\[[0-9;]*[a-zA-Z]|\x1b\[\?[0-9;]*[a-zA-Z]|\x1b\([A-Z]')
_COST_PATTERN = re.compile(r'^\s*\$?([\d]+\.[\d]+|\d+)\s*$')
_MODEL_PATTERN = re.compile(r'(claude-(?:sonnet|opus|haiku)-[\w.-]+)')
_USAGE_LINE_PATTERN = re.compile(
    r'(\S+)\s+'                           # session_id
    r'(claude-(?:sonnet|opus|haiku)-[\w.-]+)\s+'  # model
    r'([\d,]+)\s+input\s+'               # input_tokens
    r'([\d,]+)\s+output\s+'              # output_tokens
    r'([\d,]+)\s+cache\s+read\s+'        # cache_read_tokens
    r'([\d,]+)\s+cache\s+write\s+'       # cache_write_tokens
    r'\$?([\d.]+)'                        # total_cost_usd
)


def strip_ansi_codes(text: str) -> str:
    """Remove all ANSI escape sequences from text.

    Handles SGR (Select Graphic Rendition), cursor movement,
    and other common terminal escape sequences.
    """
    return _ANSI_PATTERN.sub('', text)


# Backward-compatible alias
strip_ansi = strip_ansi_codes


def parse_token_count(raw: str) -> int:
    """Parse a token count string that may contain commas or whitespace.

    Examples: '1,234' -> 1234, ' 500 ' -> 500, '0' -> 0
    Raises ValueError for non-numeric strings.
    """
    cleaned = raw.strip().replace(',', '')
    if not cleaned or not cleaned.isdigit():
        raise ValueError(f"Cannot parse token count from: {raw!r}")
    return int(cleaned)


def parse_cost_value(raw: str) -> float:
    """Parse a cost string like '$0.0042' or '0.0042' into a float.

    Handles optional '$' prefix and whitespace.
    Raises ValueError for unparseable strings.
    """
    match = _COST_PATTERN.match(raw)
    if not match:
        raise ValueError(f"Cannot parse cost value from: {raw!r}")
    return float(match.group(1))


def extract_model_name(text: str) -> str | None:
    """Extract the Claude model identifier from output text.

    Handles model strings like 'claude-sonnet-4-20250514',
    'claude-opus-4-20250514', etc. Returns first match.
    """
    match = _MODEL_PATTERN.search(text)
    return match.group(1) if match else None


def extract_usage_line(line: str) -> dict | None:
    """Extract usage data from a single line of Claude CLI output.

    Returns None if the line does not match the expected usage format.
    Strips ANSI codes before parsing.
    """
    cleaned = strip_ansi_codes(line)
    # Fast pre-filter: usage lines must contain these keywords.
    # Avoids expensive regex backtracking on long non-matching strings.
    if 'input' not in cleaned or 'cache write' not in cleaned:
        return None
    match = _USAGE_LINE_PATTERN.search(cleaned)
    if not match:
        return None
    return {
        "session_id": match.group(1),
        "model": match.group(2),
        "input_tokens": parse_token_count(match.group(3)),
        "output_tokens": parse_token_count(match.group(4)),
        "cache_read_tokens": parse_token_count(match.group(5)),
        "cache_write_tokens": parse_token_count(match.group(6)),
        "total_cost_usd": parse_cost_value(match.group(7)),
        "timestamp": None,
    }


def parse_usage_block(block: str) -> list[dict]:
    """Parse a multi-line usage output block into structured records.

    Strips ANSI codes first, then extracts all usage lines.
    Non-matching lines are silently skipped.
    """
    results = []
    for line in block.splitlines():
        record = extract_usage_line(line)
        if record is not None:
            results.append(record)
    return results


class PtyReader:
    """Non-blocking PTY reader using a background thread."""

    def __init__(self, pty):
        self.pty = pty
        self.queue = queue.Queue()
        self.running = True
        self.read_error: Exception | None = None
        self.thread = threading.Thread(target=self._reader_thread, daemon=True)
        self.thread.start()

    def _reader_thread(self):
        """Background thread that continuously reads from PTY."""
        while self.running and self.pty.isalive():
            try:
                chunk = self.pty.read(4096)
                if chunk:
                    self.queue.put(chunk)
            except EOFError:
                break
            except Exception as exc:  # noqa: BLE001
                self.read_error = exc
                print(
                    f"ERROR: PTY read failed in background reader: "
                    f"{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                alert.alert_operator(
                    what="read PTY output from Claude Code",
                    where="tools/claude-usage-scraper.py PtyReader._reader_thread",
                    cause=f"{type(exc).__name__}: {exc}",
                    consequence="PTY reader stopped; error surfaced to scrape_usage",
                )
                break

    def read(self, timeout: float = 1.0) -> str:
        """Read all available data with timeout."""
        result = ''
        end_time = time.time() + timeout
        while time.time() < end_time:
            try:
                chunk = self.queue.get(timeout=0.1)
                result += chunk
            except queue.Empty:
                if result:
                    break
        return result

    def stop(self):
        self.running = False


def parse_usage_data(raw_output: str) -> dict:
    """Parse usage percentages and reset times from Claude Code /status output."""
    text = strip_ansi_codes(raw_output)

    result = {
        "session": {"percent_used": None, "resets_at": None},
        "weekly_all": {"percent_used": None, "resets_at": None},
        "weekly_sonnet": {"percent_used": None, "resets_at": None}
    }

    # PTY output may collapse whitespace (e.g. "Currentsession", "Currentweek(allmodels)")
    # so all inter-word \s+ are replaced with \s* to handle both normal and collapsed output.

    # Session pattern - handles TUI box characters
    session_match = re.search(
        r'Current\s*session[^\d]*(\d+)\s*%\s*used.*?Reset?s?\s*([^\n\r│]+)',
        text, re.IGNORECASE | re.DOTALL
    )
    if session_match:
        result["session"]["percent_used"] = int(session_match.group(1))
        result["session"]["resets_at"] = session_match.group(2).strip()

    # Weekly all models pattern
    weekly_all_match = re.search(
        r'Current\s*week\s*\(all\s*models?\)[^\d]*(\d+)\s*%\s*used.*?Resets?\s*([^\n\r│]+)',
        text, re.IGNORECASE | re.DOTALL
    )
    if weekly_all_match:
        result["weekly_all"]["percent_used"] = int(weekly_all_match.group(1))
        result["weekly_all"]["resets_at"] = weekly_all_match.group(2).strip()

    # Weekly Sonnet only pattern - captures percentage and optional reset time
    weekly_sonnet_match = re.search(
        r'Current\s*week\s*\(Sonnet\s*only\)[^\d]*(\d+)\s*%\s*used(?:.*?Resets?\s*([^\n\r│]+))?',
        text, re.IGNORECASE | re.DOTALL
    )
    if weekly_sonnet_match:
        result["weekly_sonnet"]["percent_used"] = int(weekly_sonnet_match.group(1))
        if weekly_sonnet_match.group(2):
            result["weekly_sonnet"]["resets_at"] = weekly_sonnet_match.group(2).strip()

    return result


def scrape_usage(timeout: int = 30) -> dict:
    """
    Spawn Claude Code, navigate to /status Usage tab, and scrape the data.

    Returns dict with usage data or error information.
    """
    output_buffer = ""
    pty_process = None
    reader = None

    try:
        # Spawn Claude Code in a PTY with adequate dimensions
        pty_process = winpty.PtyProcess.spawn(['claude'], dimensions=(50, 150))

        # Create non-blocking reader
        reader = PtyReader(pty_process)

        # Wait for Claude to initialize (takes a few seconds)
        time.sleep(6)
        initial = reader.read(timeout=2.0)
        output_buffer += initial

        if reader.read_error is not None:
            cause = f"PTY read error: {type(reader.read_error).__name__}: {reader.read_error}"
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="read Claude Code usage output from PTY",
                where="tools/claude-usage-scraper.py scrape_usage",
                cause=cause,
                consequence="usage scrape failed with error status",
            )
            return {
                "status": "error",
                "error": cause,
                "raw_output": strip_ansi(output_buffer),
            }

        if not pty_process.isalive():
            msg = "Claude Code process exited unexpectedly"
            print(f"ERROR: {msg}", file=sys.stderr)
            alert.alert_operator(
                what="keep Claude Code PTY alive while scraping usage",
                where="tools/claude-usage-scraper.py scrape_usage",
                cause=msg,
                consequence="usage scrape aborted with error status",
            )
            return {
                "status": "error",
                "error": msg,
                "raw_output": strip_ansi(output_buffer),
            }

        # Type /status command
        pty_process.write('/status')
        time.sleep(1)
        _ = reader.read(timeout=1.0)  # Discard autocomplete output

        # Press Escape to dismiss autocomplete
        pty_process.write('\x1b')
        time.sleep(0.5)
        _ = reader.read(timeout=0.5)

        # Press Enter to execute /status
        pty_process.write('\r')
        time.sleep(3)

        status_output = reader.read(timeout=3.0)
        output_buffer += status_output

        # Now we're on the Status tab. Tab twice to get to Usage tab
        # Status → Config → Usage
        pty_process.write('\t')
        time.sleep(1)
        _ = reader.read(timeout=1.0)

        pty_process.write('\t')
        time.sleep(2)

        usage_output = reader.read(timeout=2.0)
        output_buffer += usage_output

        if reader.read_error is not None:
            cause = f"PTY read error: {type(reader.read_error).__name__}: {reader.read_error}"
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="read Claude Code /status usage output from PTY",
                where="tools/claude-usage-scraper.py scrape_usage",
                cause=cause,
                consequence="usage scrape failed with error status",
            )
            return {
                "status": "error",
                "error": cause,
                "raw_output": strip_ansi(output_buffer)[-2000:],
            }

        # Parse the usage data
        usage_data = parse_usage_data(output_buffer)

        required_fields = ("session", "weekly_all", "weekly_sonnet")
        missing = [
            key for key in required_fields if usage_data[key]["percent_used"] is None
        ]

        if len(missing) == len(required_fields):
            msg = "Could not parse usage data from output"
            print(f"ERROR: {msg}", file=sys.stderr)
            alert.alert_operator(
                what="parse Claude Code usage data from PTY output",
                where="tools/claude-usage-scraper.py scrape_usage",
                cause=msg,
                consequence="usage scrape failed with error status",
            )
            return {
                "status": "error",
                "error": msg,
                "raw_output": strip_ansi(output_buffer)[-2000:],
            }

        if missing:
            msg = f"Incomplete usage data parsed; missing field(s): {', '.join(missing)}"
            print(f"ERROR: {msg}", file=sys.stderr)
            alert.alert_operator(
                what="parse all three Claude Code usage fields",
                where="tools/claude-usage-scraper.py scrape_usage",
                cause=msg,
                consequence="refusing to report partial usage as success",
            )
            return {
                "status": "error",
                "error": msg,
                "raw_output": strip_ansi(output_buffer)[-2000:],
            }

        return {
            "status": "success",
            **usage_data,
        }

    except FileNotFoundError:
        msg = "Claude Code not found. Ensure 'claude' is in PATH."
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="spawn Claude Code binary for usage scraping",
            where="tools/claude-usage-scraper.py scrape_usage",
            cause=msg,
            consequence="usage scrape aborted with error status",
        )
        return {
            "status": "error",
            "error": msg,
        }
    except Exception as e:  # noqa: BLE001
        cause = f"{type(e).__name__}: {e}"
        print(f"ERROR: usage scrape failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="scrape Claude Code usage quota data",
            where="tools/claude-usage-scraper.py scrape_usage",
            cause=cause,
            consequence="usage scrape failed with error status",
        )
        return {
            "status": "error",
            "error": cause,
            "raw_output": strip_ansi(output_buffer)[-1000:] if output_buffer else None,
        }
    finally:
        # Stop the reader thread
        if reader:
            reader.stop()

        # Clean up: exit Claude Code
        if pty_process and pty_process.isalive():
            try:
                pty_process.write('\x1b')  # Escape to close dialog
                time.sleep(0.3)
                pty_process.write('/exit\r')
                time.sleep(0.5)
                if pty_process.isalive():
                    pty_process.terminate()
            except Exception as exit_exc:  # noqa: BLE001
                print(
                    f"ERROR: graceful /exit of Claude Code failed: "
                    f"{type(exit_exc).__name__}: {exit_exc}",
                    file=sys.stderr,
                )
                alert.alert_operator(
                    what="gracefully exit Claude Code PTY after scraping",
                    where="tools/claude-usage-scraper.py scrape_usage",
                    cause=f"{type(exit_exc).__name__}: {exit_exc}",
                    consequence="falling back to pty_process.terminate()",
                )
                try:
                    pty_process.terminate()
                except Exception as term_exc:  # noqa: BLE001
                    print(
                        f"ERROR: pty_process.terminate() failed: "
                        f"{type(term_exc).__name__}: {term_exc}",
                        file=sys.stderr,
                    )
                    alert.alert_operator(
                        what="terminate Claude Code PTY process after failed /exit",
                        where="tools/claude-usage-scraper.py scrape_usage",
                        cause=f"{type(term_exc).__name__}: {term_exc}",
                        consequence="Claude Code process may remain running in background",
                    )


def append_to_log(log_path: Path, data: dict):
    """Append a NDJSON (newline-delimited JSON) log entry.

    Each line is a complete JSON object for easy parsing by log aggregators
    (Splunk, Datadog, etc.) and standard tools like jq.
    """
    # Ensure timestamp is present
    if "timestamp" not in data:
        data["timestamp"] = datetime.now(UTC).isoformat()

    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(data) + "\n")


def main():
    _require_winpty()
    parser = argparse.ArgumentParser(
        description="Scrape Claude Code usage quota data via terminal automation",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  poetry run python tools/claude-usage-scraper.py
  poetry run python tools/claude-usage-scraper.py --log ~/Projects/claude-usage.log
  poetry run python tools/claude-usage-scraper.py --timeout 45
        """
    )
    parser.add_argument(
        "--log", "-l",
        default=None,
        help="Path to append NDJSON log entries (one JSON object per line)"
    )
    parser.add_argument(
        "--timeout", "-t",
        type=int,
        default=30,
        help="Timeout in seconds (default: 30)"
    )
    parser.add_argument(
        "--quiet", "-q",
        action="store_true",
        help="Suppress JSON output to stdout (only write to log if specified)"
    )

    args = parser.parse_args()

    # Scrape usage data
    result = scrape_usage(timeout=args.timeout)

    # Add timestamp
    result["timestamp"] = datetime.now(UTC).isoformat()

    # Append to log if specified
    if args.log:
        log_path = Path(args.log).expanduser()
        append_to_log(log_path, result)

    # Output JSON to stdout
    if not args.quiet:
        print(json.dumps(result, indent=2))

    # Exit with error code if scraping failed
    if result["status"] != "success":
        err_msg = result.get("error", "unknown scrape failure")
        print(f"ERROR: claude-usage-scraper failed: {err_msg}", file=sys.stderr)
        alert.alert_operator(
            what="complete Claude Code usage scrape CLI run",
            where="tools/claude-usage-scraper.py main",
            cause=str(err_msg),
            consequence="usage scrape exited with code 1",
        )
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
