"""Shared policy for the optional, read-only advisory checks."""
import subprocess


def maintained(inventory):
    # Include new releases even before the follow-up registration PR lands.
    return [p for p in inventory["packages"] if p["status"] in ("active", "unregistered")]


def problem(error):
    """Do not print raw vendor responses, CLI arguments or authentication errors."""
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)) or isinstance(
            getattr(error, "reason", None), TimeoutError):
        return "timeout"
    if getattr(error, "code", None) == 429 or (getattr(error, "headers", None) or {}).get("X-RateLimit-Remaining") == "0":
        return "rate limited"
    if isinstance(error, subprocess.CalledProcessError):
        message = str(error.stderr).lower()
        if "rate limit" in message or "http 429" in message:
            return "rate limited"
        if "timed out" in message:
            return "timeout"
    if isinstance(error, (ValueError, KeyError, TypeError, IndexError, AttributeError)):
        return "invalid data"
    return "unavailable"
