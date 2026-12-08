"""OAUTHBEARER tokens for librdkafka clients on MSK, signed with the instance role.

The token is AWS's presigned `kafka-cluster:Connect` request, built by
aws-msk-iam-sasl-signer-python from the same metadata-service-only credentials
as the cloud version's S3 client (ADR-0062). librdkafka calls the callback
before the first connection and again before the token expires.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Protocol, cast

from runtime.s3.boto_transport import _refuse_ambient_aws, instance_role_provider


class _Signer(Protocol):
    def generate_auth_token_from_credentials_provider(
        self, region: str, aws_credentials_provider: object
    ) -> tuple[str, int]: ...


def msk_token_callback(region: str) -> Callable[[str], tuple[str, float]]:
    """Return confluent-kafka's `oauth_cb`: token and absolute expiry in seconds."""
    _refuse_ambient_aws()
    signer = cast(
        _Signer,
        importlib.import_module("aws_msk_iam_sasl_signer.MSKAuthTokenProvider"),
    )
    provider = instance_role_provider()

    def callback(oauth_config: str) -> tuple[str, float]:
        token, expiry_ms = signer.generate_auth_token_from_credentials_provider(
            region, provider
        )
        return token, expiry_ms / 1000

    return callback
