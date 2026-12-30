from unittest import mock

import ckan.logic as logic
import ckan.tests.factories as factories
import ckan.tests.helpers as helpers
import pytest
from ckan import model


@pytest.mark.ckan_config(
    "ckan.plugins",
    "ogdch",
)
@pytest.mark.usefixtures("with_plugins")
class TestAuth(object):
    @mock.patch("flask_login.utils._get_user")
    def test_auth_user_list_anonymous(self, current_user):
        # user_list API should not be accessible by anonymous users
        current_user.return_value = mock.Mock(is_anonymous=True)
        context = {"user": None, "model": model}
        with pytest.raises(logic.NotAuthorized):
            helpers.call_auth("user_list", context=context)

    def test_auth_user_list_authed_user(self):
        # user_list API should not be accessible by non-sysadmin users
        eunice_user = factories.User()
        context = {"user": eunice_user["name"], "model": model}
        with pytest.raises(logic.NotAuthorized):
            assert helpers.call_auth("user_list", context=context)

    def test_user_list_email_parameter_user(self):
        # using the 'email' parameter is not allowed (unless sysadmin)
        eunice_user = factories.User()
        context = {"user": eunice_user["name"], "model": model}
        with pytest.raises(logic.NotAuthorized):
            helpers.call_auth("user_list", email="a@example.com", context=context)

    def test_auth_user_list_sysadmin(self):
        # sysadmins can access the user_list
        sally_sysadmin = factories.Sysadmin()
        context = {"user": sally_sysadmin["name"], "model": model}
        assert helpers.call_auth("user_list", context=context)

    def test_user_list_email_parameter_sysadmin(self):
        # sysadmins can even use the 'email' parameter
        sally_sysadmin = factories.Sysadmin()
        context = {"user": sally_sysadmin["name"], "model": model}
        assert helpers.call_auth("user_list", email="a@example.com", context=context)
