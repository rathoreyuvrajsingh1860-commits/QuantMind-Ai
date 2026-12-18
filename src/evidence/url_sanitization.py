import urllib.parse


def redact_source_url(url: str | None) -> str | None:
    """Remove credentials and sensitive query parameters from a source URL."""
    if not url:
        return None

    parsed = urllib.parse.urlsplit(url)

    sensitive_names = {
        "apikey", "token", "accesstoken", "refreshtoken",
        "secret", "clientsecret", "password", "passwd", "pwd",
        "auth", "authorization", "bearer", "idtoken", "jwt",
        "signature", "sig", "session", "sessionid", "cookie",
        "credential", "credentials",
    }

    redacted_params = []

    for key, value in urllib.parse.parse_qsl(
        parsed.query, keep_blank_values=True
    ):
        normalized = key.lower().replace("-", "").replace("_", "")

        is_sensitive = (
            normalized in sensitive_names
            or (
                normalized.startswith("x")
                and normalized[1:] in sensitive_names
            )
            or (
                normalized.startswith("client")
                and normalized[6:] in sensitive_names
            )
        )

        redacted_params.append(
            (key, "[REDACTED]" if is_sensitive else value)
        )

    netloc = parsed.netloc
    if "@" in netloc:
        netloc = "[REDACTED]@" + netloc.rsplit("@", 1)[1]

    return urllib.parse.urlunsplit(
        parsed._replace(
            netloc=netloc,
            query=urllib.parse.urlencode(redacted_params),
        )
    )
