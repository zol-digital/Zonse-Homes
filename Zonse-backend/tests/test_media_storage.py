from datetime import datetime, timezone
from io import BytesIO

import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

from app.config import settings
from app.storage import LocalObjectStorage, R2ObjectStorage, StoredObject


def test_r2_provider_uses_private_s3_compatible_object_operations(monkeypatch):
    monkeypatch.setattr(settings, "R2_ACCOUNT_ID", "test-account")
    monkeypatch.setattr(settings, "R2_ACCESS_KEY_ID", "test-access-key")
    monkeypatch.setattr(settings, "R2_SECRET_ACCESS_KEY", "test-secret-key")
    monkeypatch.setattr(settings, "R2_BUCKET_NAME", "private-media")
    monkeypatch.setattr(
        settings,
        "R2_ENDPOINT_URL",
        "https://test-account.r2.cloudflarestorage.com",
    )
    provider = R2ObjectStorage()
    assert provider._client.meta.endpoint_url == (
        "https://test-account.r2.cloudflarestorage.com"
    )
    payload = b"private image bytes"
    last_modified = datetime(2026, 11, 3, tzinfo=timezone.utc)
    with Stubber(provider._client) as stubber:
        stubber.add_response(
            "put_object",
            {},
            {
                "Bucket": "private-media",
                "Key": "media/asset/original",
                "Body": payload,
                "ContentType": "image/png",
            },
        )
        stubber.add_response(
            "get_object",
            {
                "Body": StreamingBody(BytesIO(payload), len(payload)),
                "ContentLength": len(payload),
                "ContentType": "image/png",
            },
            {"Bucket": "private-media", "Key": "media/asset/original"},
        )
        stubber.add_response(
            "delete_object",
            {},
            {"Bucket": "private-media", "Key": "media/asset/original"},
        )
        stubber.add_response(
            "list_objects_v2",
            {
                "IsTruncated": False,
                "Contents": [
                    {
                        "Key": "media/asset/original",
                        "LastModified": last_modified,
                        "Size": len(payload),
                    }
                ],
            },
            {"Bucket": "private-media", "Prefix": "media/"},
        )
        provider.put("media/asset/original", payload, "image/png")
        assert provider.get("media/asset/original") == payload
        provider.delete("media/asset/original")
        assert provider.list("media/") == [
            StoredObject(
                key="media/asset/original",
                last_modified=last_modified,
                size=len(payload),
            )
        ]
        stubber.assert_no_pending_responses()


def test_object_providers_reject_path_traversal(tmp_path):
    provider = LocalObjectStorage(tmp_path / "objects")

    with pytest.raises(ValueError, match="Object key is invalid"):
        provider.put("../outside", b"private", "image/png")
    assert not (tmp_path / "outside").exists()
