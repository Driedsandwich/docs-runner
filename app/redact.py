import re


def redact(text: str, secret: str | tuple[str, ...] = "") -> str:
    secrets = (secret,) if isinstance(secret, str) else secret
    for value in sorted(set(secrets), key=len, reverse=True):
        if value:
            text = text.replace(value, "[REDACTED]")
    text = re.sub(r"(?i)\b(?:sk-[\w-]{12,}|ghp_[\w]{12,}|github_pat_[\w]{12,})", "[REDACTED]", text)
    text = re.sub(r"(?i)(bearer\s+)[^\s\"'<>]+", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)((?:api[_-]?key|access[_-]?token|password|secret)\s*[=:]\s*)[^\s<>]+", r"\1[REDACTED]", text)
    return text

