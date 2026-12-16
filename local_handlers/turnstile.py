#!/usr/bin/env python3
"""Shared Cloudflare Turnstile configuration and verification helpers."""
import logging
import os

import requests

logger = logging.getLogger(__name__)
SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
MAX_TOKEN_LENGTH = 2048


def get_turnstile_site_key() -> str | None:
    """Return the public site key configured for this deployment."""
    return os.getenv("CF_TURNSTILE_SITE_KEY") or None


def turnstile_is_configured() -> bool:
    """Return whether all required Turnstile settings are present."""
    hostname_setting = os.getenv("CF_TURNSTILE_HOSTNAMES", "")
    return bool(
        os.getenv("CF_TURNSTILE_SITE_KEY")
        and os.getenv("CF_TURNSTILE_SECRET_KEY")
        and any(hostname.strip() for hostname in hostname_setting.split(","))
    )


def verify_turnstile_token(
    token: str | None,
    remote_ip: str | None,
    expected_action: str,
) -> bool:
    """Verify a single-use token and enforce the expected action and hostname.

    Turnstile remains optional when no settings are provided. Partial
    configuration fails closed so a deployment cannot silently bypass a
    partially enabled challenge.
    """
    site_key = os.getenv("CF_TURNSTILE_SITE_KEY")
    secret_key = os.getenv("CF_TURNSTILE_SECRET_KEY")
    hostname_setting = os.getenv("CF_TURNSTILE_HOSTNAMES")

    if not any((site_key, secret_key, hostname_setting)):
        return True

    expected_hostnames = {
        hostname.strip().casefold()
        for hostname in (hostname_setting or "").split(",")
        if hostname.strip()
    }
    if not site_key or not secret_key or not expected_hostnames:
        logger.error("Turnstile configuration is incomplete; rejecting submission")
        return False

    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        logger.warning("Missing or invalid Turnstile token")
        return False

    verification_data = {
        "secret": secret_key,
        "response": token,
    }
    if remote_ip:
        verification_data["remoteip"] = remote_ip

    try:
        response = requests.post(
            SITEVERIFY_URL,
            data=verification_data,
            timeout=10,
        )
        response.raise_for_status()
        result = response.json()
    except (requests.RequestException, ValueError):
        logger.exception("Turnstile verification request failed")
        return False

    if not isinstance(result, dict):
        logger.warning("Turnstile verification returned an invalid response")
        return False

    hostname = result.get("hostname")
    if (
        result.get("success") is not True
        or result.get("action") != expected_action
        or not isinstance(hostname, str)
        or hostname.casefold() not in expected_hostnames
    ):
        logger.warning(
            "Turnstile verification rejected; errors=%s",
            result.get("error-codes", "unknown"),
        )
        return False

    return True
