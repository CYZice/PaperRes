import requests

from app.services.external_errors import classify_external_error


def test_external_error_classifier_keeps_transient_and_permanent_failures_separate():
    timeout = classify_external_error(requests.Timeout("provider timed out"))
    invalid = classify_external_error(RuntimeError("invalid PDF format"))
    limited = classify_external_error(RuntimeError("HTTP 429 rate limit"))

    assert (timeout.code, timeout.retryable, timeout.recovery_action) == (
        "PROVIDER_TIMEOUT", True, "retry_later"
    )
    assert (invalid.domain, invalid.retryable, invalid.recovery_action) == (
        "input", False, "fix_input"
    )
    assert (limited.code, limited.retryable, limited.recovery_action) == (
        "EXTERNAL_RATE_LIMITED", True, "cooldown_and_retry"
    )
