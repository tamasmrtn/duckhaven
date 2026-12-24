"""What the API says at startup about how it is configured."""

import pytest

from api.main import _warn_of_default_store_login


@pytest.mark.parametrize(
    ("secret", "warns"), [("duckhaven", True), ("my-own", False), (None, False)]
)
def test_the_stores_published_login_is_warned_about(monkeypatch, caplog, secret, warns):
    """Only while the stack sets it: a deployment without the bundled store sets none."""
    if secret is None:
        monkeypatch.delenv("S3_SECRET_KEY", raising=False)
    else:
        monkeypatch.setenv("S3_SECRET_KEY", secret)
    _warn_of_default_store_login()
    assert ("OBJECT_STORE_SECRET_KEY" in caplog.text) is warns
