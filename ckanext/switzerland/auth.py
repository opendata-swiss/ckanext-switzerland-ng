from ckan.common import _, config
from ckan.logic.auth import restrict_anon
from ckan.types import Context, DataDict, AuthResult

import ckan.plugins.toolkit as tk
from ckan.logic.auth import get as auth_get

"""Auth functions for ogdch_* read actions.

These map onto core package_show / package_search so the auth audit
expects an explicit check_access, and so the actions stay on the same
permission model as the core API. Anonymous access is allowed; private
packages are still hidden by package_show / package_search themselves.
"""

@tk.auth_allow_anonymous_access
def ogdch_package_show(context, data_dict):
    return auth_get.package_show(context, data_dict)


@tk.auth_allow_anonymous_access
def ogdch_showcase_search(context, data_dict):
    return auth_get.package_search(context, data_dict)


@tk.auth_allow_anonymous_access
def ogdch_dataset_by_identifier(context, data_dict):
    return auth_get.package_search(context, data_dict)


@tk.auth_allow_anonymous_access
def ogdch_dataset_by_permalink(context, data_dict):
    return auth_get.package_search(context, data_dict)


"""Overwritten auth function(s) from CKAN core
"""


def user_list(context: Context, data_dict: DataDict) -> AuthResult:
    # Users list is visible by default
    if data_dict.get('email'):
        # only sysadmins can specify the 'email' parameter
        return {'success': False}
    if not config.get('ckan.auth.public_user_details'):
        return restrict_anon(context)
    else:
        return {'success': True}
