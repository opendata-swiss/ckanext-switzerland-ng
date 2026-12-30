from unittest import mock

import ckan.logic as logic
import ckan.tests.helpers as helpers
import pytest
from ckan import model


@pytest.mark.ckan_config("ckan.auth.public_user_details", False)
@pytest.mark.ckan_config(
    "ckan.plugins",
    "ogdch",
)
class TestAuth(object):
    @mock.patch("flask_login.utils._get_user")
    def test_auth_user_list(self, current_user):
        current_user.return_value = mock.Mock(is_anonymous=True)
        context = {"user": None, "model": model}
        with pytest.raises(logic.NotAuthorized):
            helpers.call_auth("user_list", context=context)

    def test_authed_user_list(self):
        context = {"user": None, "model": model}
        assert helpers.call_auth("user_list", context=context)

    def test_user_list_email_parameter(self):
        context = {"user": None, "model": model}
        # using the 'email' parameter is not allowed (unless sysadmin)
        with pytest.raises(logic.NotAuthorized):
            helpers.call_auth("user_list", email="a@example.com", context=context)
