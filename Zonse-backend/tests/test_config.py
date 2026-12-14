from app.config import Settings
import pytest
from sqlalchemy.engine import make_url


def _configure_r2(monkeypatch):
    monkeypatch.setenv("R2_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "test-access-key")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "test-secret-key")
    monkeypatch.setenv("R2_BUCKET_NAME", "test-private-media")


def test_settings_builds_database_uri_when_not_provided(monkeypatch):
    monkeypatch.delenv("SQLALCHEMY_DATABASE_URI", raising=False)
    monkeypatch.setenv("POSTGRES_SERVER", "db")
    monkeypatch.setenv("POSTGRES_USER", "zonse_user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "zonse_password")
    monkeypatch.setenv("POSTGRES_DB", "zonse_db")
    monkeypatch.setenv("POSTGRES_PORT", "5432")

    settings = Settings()

    assert settings.SQLALCHEMY_DATABASE_URI.startswith("postgresql+")
    assert "zonse_user:zonse_password@db:5432/zonse_db" in settings.SQLALCHEMY_DATABASE_URI


def test_settings_escapes_special_characters_in_postgres_password(monkeypatch):
    monkeypatch.delenv("SQLALCHEMY_DATABASE_URI", raising=False)
    monkeypatch.setenv("POSTGRES_SERVER", "db")
    monkeypatch.setenv("POSTGRES_USER", "zonse_user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "p@ss:/?#%word")
    monkeypatch.setenv("POSTGRES_DB", "zonse_db")
    monkeypatch.setenv("POSTGRES_PORT", "5432")

    settings = Settings()

    parsed_url = make_url(settings.SQLALCHEMY_DATABASE_URI)
    assert parsed_url.username == "zonse_user"
    assert parsed_url.password == "p@ss:/?#%word"
    assert parsed_url.host == "db"
    assert parsed_url.database == "zonse_db"


def test_session_settings_default_to_lax_development_cookies(monkeypatch):
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    monkeypatch.delenv("SESSION_COOKIE_SAMESITE", raising=False)
    monkeypatch.delenv("SESSION_COOKIE_NAME", raising=False)
    monkeypatch.delenv("SESSION_LIFETIME_SECONDS", raising=False)
    monkeypatch.delenv("SESSION_CSRF_TRUSTED_ORIGINS", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")

    settings = Settings()

    assert settings.SESSION_COOKIE_NAME == "zonse_session"
    assert settings.SESSION_LIFETIME_SECONDS == 86400
    assert settings.SESSION_COOKIE_SAMESITE == "lax"
    assert settings.SESSION_COOKIE_SECURE is False
    assert settings.SESSION_CSRF_TRUSTED_ORIGINS == ()


def test_production_session_cookies_are_secure(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    _configure_r2(monkeypatch)
    monkeypatch.setenv(
        "REPORT_IP_HASH_SECRET",
        "configured-report-ip-hash-secret-at-least-32-bytes",
    )
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    monkeypatch.setenv("SESSION_COOKIE_SAMESITE", "lax")
    monkeypatch.delenv("SQLALCHEMY_DATABASE_URI", raising=False)
    monkeypatch.setenv("POSTGRES_SERVER", "db.example.test")
    monkeypatch.setenv("POSTGRES_USER", "zonse_app")
    monkeypatch.setenv("POSTGRES_PASSWORD", "configured-production-secret")
    monkeypatch.setenv("POSTGRES_DB", "zonse_production")

    settings = Settings()

    assert settings.SESSION_COOKIE_SECURE is True


def test_production_requires_explicit_database_configuration(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(
        "REPORT_IP_HASH_SECRET",
        "configured-report-ip-hash-secret-at-least-32-bytes",
    )
    monkeypatch.delenv("SQLALCHEMY_DATABASE_URI", raising=False)
    for key in ("POSTGRES_SERVER", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
        monkeypatch.delenv(key, raising=False)

    with pytest.raises(ValueError, match="requires explicit database settings"):
        Settings()


@pytest.mark.parametrize(
    "password",
    ["postgres", "zonse_password", "replace_with_a_local_password"],
)
def test_production_rejects_development_database_password_fallbacks(
    monkeypatch,
    password,
):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(
        "REPORT_IP_HASH_SECRET",
        "configured-report-ip-hash-secret-at-least-32-bytes",
    )
    monkeypatch.delenv("SQLALCHEMY_DATABASE_URI", raising=False)
    monkeypatch.setenv("POSTGRES_SERVER", "db.example.test")
    monkeypatch.setenv("POSTGRES_USER", "zonse_app")
    monkeypatch.setenv("POSTGRES_PASSWORD", password)
    monkeypatch.setenv("POSTGRES_DB", "zonse_production")

    with pytest.raises(ValueError, match="development defaults"):
        Settings()


def test_production_rejects_development_credentials_in_database_uri(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(
        "REPORT_IP_HASH_SECRET",
        "configured-report-ip-hash-secret-at-least-32-bytes",
    )
    monkeypatch.setenv(
        "SQLALCHEMY_DATABASE_URI",
        "postgresql+psycopg://zonse_user:zonse_password@db.example.test/zonse",
    )

    with pytest.raises(ValueError, match="development defaults"):
        Settings()


def test_production_accepts_explicit_database_uri(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    _configure_r2(monkeypatch)
    monkeypatch.setenv(
        "REPORT_IP_HASH_SECRET",
        "configured-report-ip-hash-secret-at-least-32-bytes",
    )
    database_uri = (
        "postgresql+psycopg://zonse_app:strong-secret@db.example.test/zonse"
    )
    monkeypatch.setenv("SQLALCHEMY_DATABASE_URI", database_uri)

    settings = Settings()

    assert settings.SQLALCHEMY_DATABASE_URI == database_uri


def test_session_cookie_settings_reject_insecure_production_and_invalid_values(
    monkeypatch,
):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(
        "REPORT_IP_HASH_SECRET",
        "configured-report-ip-hash-secret-at-least-32-bytes",
    )
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("POSTGRES_SERVER", "db.example.test")
    monkeypatch.setenv("POSTGRES_USER", "zonse_app")
    monkeypatch.setenv("POSTGRES_PASSWORD", "configured-production-secret")
    monkeypatch.setenv("POSTGRES_DB", "zonse_production")
    monkeypatch.delenv("SQLALCHEMY_DATABASE_URI", raising=False)

    with pytest.raises(ValueError, match="Secure in production"):
        Settings()

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("SESSION_COOKIE_SAMESITE", "none")
    with pytest.raises(ValueError, match="SameSite=None"):
        Settings()


def test_production_requires_a_dedicated_report_ip_hash_secret(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(
        "SQLALCHEMY_DATABASE_URI",
        "postgresql+psycopg://user:valid-secret@db.example.test/zonse",
    )
    monkeypatch.delenv("REPORT_IP_HASH_SECRET", raising=False)

    with pytest.raises(ValueError, match="REPORT_IP_HASH_SECRET"):
        Settings()


def test_session_settings_parse_trusted_origins_and_reject_paths(monkeypatch):
    monkeypatch.setenv(
        "SESSION_CSRF_TRUSTED_ORIGINS",
        "https://app.example.test, http://localhost:5173/",
    )

    settings = Settings()

    assert settings.SESSION_CSRF_TRUSTED_ORIGINS == (
        "https://app.example.test",
        "http://localhost:5173",
    )

    monkeypatch.setenv("SESSION_CSRF_TRUSTED_ORIGINS", "https://example.test/path")
    with pytest.raises(ValueError, match="invalid origin"):
        Settings()


def test_session_settings_reject_invalid_cookie_names(monkeypatch):
    monkeypatch.setenv("SESSION_COOKIE_NAME", "session; secure")

    with pytest.raises(ValueError, match="valid cookie name"):
        Settings()


def test_image_storage_settings_are_configurable(tmp_path, monkeypatch):
    upload_directory = tmp_path / "configured-uploads"
    monkeypatch.setenv("UPLOAD_DIR", str(upload_directory))
    monkeypatch.setenv("MAX_IMAGE_UPLOAD_BYTES", "5242880")
    monkeypatch.setenv("MAX_IMAGES_PER_LISTING", "12")
    monkeypatch.setenv("MAX_IMAGE_WIDTH", "3000")
    monkeypatch.setenv("MAX_IMAGE_HEIGHT", "2000")

    settings = Settings()

    assert settings.UPLOAD_DIR == upload_directory.resolve()
    assert settings.MAX_IMAGE_UPLOAD_BYTES == 5 * 1024 * 1024
    assert settings.MAX_IMAGES_PER_LISTING == 12
    assert settings.MAX_IMAGE_WIDTH == 3000
    assert settings.MAX_IMAGE_HEIGHT == 2000


def test_image_storage_settings_use_safe_defaults(monkeypatch):
    monkeypatch.delenv("UPLOAD_DIR", raising=False)
    monkeypatch.delenv("MAX_IMAGE_UPLOAD_BYTES", raising=False)
    monkeypatch.delenv("MAX_IMAGES_PER_LISTING", raising=False)
    monkeypatch.delenv("MAX_IMAGE_WIDTH", raising=False)
    monkeypatch.delenv("MAX_IMAGE_HEIGHT", raising=False)

    settings = Settings()

    assert settings.UPLOAD_DIR.name == "uploads"
    assert settings.MAX_IMAGE_UPLOAD_BYTES == 10 * 1024 * 1024
    assert settings.MAX_IMAGES_PER_LISTING == 20
    assert settings.MAX_IMAGE_WIDTH == 4000
    assert settings.MAX_IMAGE_HEIGHT == 4000


def test_production_storage_requires_r2_and_all_connection_settings(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(
        "REPORT_IP_HASH_SECRET",
        "configured-report-ip-hash-secret-at-least-32-bytes",
    )
    monkeypatch.setenv("POSTGRES_SERVER", "db.example.test")
    monkeypatch.setenv("POSTGRES_USER", "zonse_app")
    monkeypatch.setenv("POSTGRES_PASSWORD", "configured-production-secret")
    monkeypatch.setenv("POSTGRES_DB", "zonse_production")
    monkeypatch.delenv("SQLALCHEMY_DATABASE_URI", raising=False)
    for key in (
        "R2_ACCOUNT_ID",
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
        "R2_BUCKET_NAME",
    ):
        monkeypatch.delenv(key, raising=False)

    with pytest.raises(ValueError, match="R2 storage requires"):
        Settings()

    _configure_r2(monkeypatch)
    settings = Settings()
    assert settings.MEDIA_STORAGE_PROVIDER == "r2"
    assert settings.R2_ENDPOINT_URL == "https://test-account.r2.cloudflarestorage.com"
    assert settings.R2_SECRET_ACCESS_KEY == "test-secret-key"


@pytest.mark.parametrize(
    ("name", "value"),
    (
        ("MAX_IMAGES_PER_LISTING", "0"),
        ("MAX_IMAGE_WIDTH", "invalid"),
        ("MAX_IMAGE_HEIGHT", "-1"),
    ),
)
def test_image_count_and_dimension_limits_must_be_positive_integers(
    monkeypatch,
    name,
    value,
):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        Settings()


def test_image_storage_settings_reject_empty_directory(monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", " ")

    with pytest.raises(ValueError, match="UPLOAD_DIR must not be empty"):
        Settings()


@pytest.mark.parametrize("max_image_upload_bytes", ("0", "-1", "invalid"))
def test_image_storage_settings_reject_invalid_size_limits(
    monkeypatch,
    max_image_upload_bytes,
):
    monkeypatch.setenv("MAX_IMAGE_UPLOAD_BYTES", max_image_upload_bytes)

    with pytest.raises(ValueError, match="MAX_IMAGE_UPLOAD_BYTES"):
        Settings()
