import pytest

from mocks.common import send_mail


@pytest.mark.parametrize("to", ["someone@gmail.com", "x@mock.local.evil.com", "a@notmock.local"])
def test_mock_mailer_refuses_real_addresses(to):
    with pytest.raises(ValueError):
        send_mail(from_addr="a@streamco.mock.local", to_addr=to, subject="s", body="b")
