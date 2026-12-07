import io
import json
import logging
import re
from copy import deepcopy
from pathlib import Path

import ckan.plugins.toolkit as tk
import ckan.tests.factories as factories
import ckanext.dcatapchharvest as dcatapchharvest
import pytest
from ckan.lib.helpers import url_for
from ckan.logic import NotAuthorized, NotFound, ValidationError

from ckanext.switzerland.logic import _create_or_update_dataset
from ckanext.switzerland.tests.conftest import dataset_dict, get_context

log = logging.getLogger(__name__)


def check_email(email, address, name, subject):
    assert email[1] == "ckan@localhost"
    assert email[2] == [address]
    assert name in email[3]
    assert subject in email[3]


def force_reset_passwords(app, user, data_dict):
    url = url_for(
        "api.action",
        logic_function="ogdch_force_reset_passwords",
        ver=3,
    )
    resp = app.post(
        url,
        headers={"Authorization": user["token"]},
        data=data_dict,
    )
    return resp.json["result"]


@pytest.mark.ckan_config("ckan.plugins", "ogdch password_policy")
@pytest.mark.ckan_config("smtp.mail_from", "ckan@localhost")
@pytest.mark.usefixtures("with_plugins", "clean_db")
class TestForceResetPasswords(object):
    def test_reset_single_user_password(self, app, site_user, users):
        initial_user = tk.get_action("user_show")(
            get_context(), {"id": "user0", "include_password_hash": True}
        )

        initial_other_user_passwords = {}
        for user in ["user1", "user2", site_user]:
            initial_other_user_passwords[user] = tk.get_action("user_show")(
                get_context(), {"id": user, "include_password_hash": True}
            )["password_hash"]

        sysadmin_user = factories.SysadminWithToken()
        result = force_reset_passwords(
            app, sysadmin_user, data_dict={"user": "user0", "notify": False}
        )

        updated_user = tk.get_action("user_show")(
            get_context(), {"id": "user1", "include_password_hash": True}
        )
        other_user_passwords_after_reset = {}
        for user in ["user1", "user2", site_user]:
            other_user_passwords_after_reset[user] = tk.get_action("user_show")(
                get_context(), {"id": user, "include_password_hash": True}
            )["password_hash"]

        assert ["user0"] == result["success_users"]
        assert {} == result["errors"]
        assert updated_user["password_hash"] != initial_user["password_hash"]
        assert initial_other_user_passwords == other_user_passwords_after_reset

    def test_reset_multiple_user_passwords(self, app, users):
        sysadmin_user = factories.SysadminWithToken()
        sysadmin_name = sysadmin_user["name"]
        users.append(sysadmin_name)
        initial_user_passwords = {}

        # We have four users in total: ["user0", "user1", "user2", sysadmin_name]
        for user in users:
            initial_user_passwords[user] = tk.get_action("user_show")(
                get_context(), {"id": user, "include_password_hash": True}
            )["password_hash"]

        force_reset_passwords(
            app, sysadmin_user, data_dict={"limit": "2", "offset": "1"}
        )

        user_passwords_after_update = {}
        for user in users:
            user_passwords_after_update[user] = tk.get_action("user_show")(
                get_context(), {"id": user, "include_password_hash": True}
            )["password_hash"]

        assert initial_user_passwords["user0"] != user_passwords_after_update["user0"]
        assert initial_user_passwords["user1"] != user_passwords_after_update["user1"]
        assert initial_user_passwords["user2"] == user_passwords_after_update["user2"]
        assert (
            initial_user_passwords[sysadmin_name]
            == user_passwords_after_update[sysadmin_name]
        )

    def test_own_password_is_not_reset_single_user_password(self, app):
        sysadmin_user = factories.SysadminWithToken()
        sysadmin_name = sysadmin_user["name"]

        result = force_reset_passwords(
            app, sysadmin_user, data_dict={"user": sysadmin_name}
        )

        assert [] == result["success_users"]
        assert (
            f"Not resetting password for the signed-in user {sysadmin_name}"
            == result["errors"][sysadmin_name]
        )

    def test_own_password_is_not_reset_multiple_user_passwords(
        self, app, users, mail_server
    ):
        # The list of users we act upon when resetting multiple user's passwords is
        # sorted by display_name. Set the sysadmin's fullname (used as their
        # display_name), so we know they will be sorted after the three regular users.
        sysadmin_user = factories.SysadminWithToken(fullname="xxx_sysadmin_xxx")
        sysadmin_name = sysadmin_user["name"]
        users.append(sysadmin_name)

        # We have four users in total: ["user0", "user1", "user2", "xxx_sysadmin_xxx"]
        result = force_reset_passwords(
            app, sysadmin_user, data_dict={"limit": "2", "offset": "2"}
        )

        assert ["user2"] == result["success_users"]
        assert (
            f"Not resetting password for the signed-in user {sysadmin_name}"
            == result["errors"][sysadmin_name]
        )

    def test_sending_reset_link_default(self, app, users, mail_server):
        sysadmin_user = factories.SysadminWithToken()
        force_reset_passwords(app, sysadmin_user, data_dict={"user": "user0"})

        email = mail_server.get_smtp_messages()[0]
        check_email(
            email, "user0@example.org", "user0", "Reset your password - opendata.swiss"
        )

    def test_sending_reset_link_notify_true(self, app, users, mail_server):
        sysadmin_user = factories.SysadminWithToken()
        force_reset_passwords(
            app, sysadmin_user, data_dict={"user": "user0", "notify": True}
        )

        email = mail_server.get_smtp_messages()[0]
        check_email(
            email, "user0@example.org", "user0", "Reset your password - opendata.swiss"
        )

    def test_sending_reset_link_notify_false(self, app, users, mail_server):
        sysadmin_user = factories.SysadminWithToken()
        force_reset_passwords(
            app, sysadmin_user, data_dict={"user": "user0", "notify": False}
        )

        assert len(mail_server.get_smtp_messages()) == 0


def _member_ids(group_id):
    members = tk.get_action("member_list")(
        {"ignore_auth": True},
        {"id": group_id, "object_type": "user"},
    )
    return [member[0] for member in members]


def test_xml_import_updates_as_the_caller(monkeypatch):
    """package_update must see the caller, not the site user.

    The identifier lookup runs with a copy of the caller context so a search
    that mutates context cannot change who package_update writes as.
    """
    captured = {}

    class FakeHarvester:
        def _gen_new_name(self, title):
            return "generated-name"

    class FakePlugin:
        def update_package_schema(self):
            return {}

    def by_identifier(context, data_dict):
        context["user"] = "default"
        context["auth_user_obj"] = "site-user"
        return {
            "name": "population-2026",
            "id": "pkg-id",
            "private": True,
            "resources": [],
        }

    def package_update(context, data_dict):
        captured["user"] = context.get("user")
        captured["ignore_auth"] = context.get("ignore_auth")
        return data_dict

    monkeypatch.setattr(
        "ckanext.switzerland.logic.SwissDCATRDFHarvester", FakeHarvester
    )
    monkeypatch.setattr(
        "ckanext.switzerland.logic.lib_plugins.lookup_package_plugin",
        lambda package_type: FakePlugin(),
    )
    monkeypatch.setattr(
        "ckanext.switzerland.logic.tk.get_action",
        lambda name: {
            "ogdch_dataset_by_identifier": by_identifier,
            "package_update": package_update,
        }[name],
    )
    monkeypatch.setattr("ckanext.switzerland.logic.h.flash_success", lambda msg: None)

    _create_or_update_dataset(
        {"title": "changed", "identifier": "population-2026", "resources": []},
        {"user": "editor-user"},
    )

    assert captured["user"] == "editor-user"
    assert not captured["ignore_auth"]


def test_xml_import_creates_as_the_caller(monkeypatch):
    captured = {}

    class FakeHarvester:
        def _gen_new_name(self, title):
            return "generated-name"

    class FakePlugin:
        def create_package_schema(self):
            return {}

    def by_identifier(context, data_dict):
        context["user"] = "default"
        raise NotFound

    def package_create(context, data_dict):
        captured["user"] = context.get("user")
        captured["ignore_auth"] = context.get("ignore_auth")
        return data_dict

    monkeypatch.setattr(
        "ckanext.switzerland.logic.SwissDCATRDFHarvester", FakeHarvester
    )
    monkeypatch.setattr(
        "ckanext.switzerland.logic.lib_plugins.lookup_package_plugin",
        lambda package_type: FakePlugin(),
    )
    monkeypatch.setattr(
        "ckanext.switzerland.logic.tk.get_action",
        lambda name: {
            "ogdch_dataset_by_identifier": by_identifier,
            "package_create": package_create,
        }[name],
    )
    monkeypatch.setattr(
        "ckanext.switzerland.logic.tk.get_validator", lambda name: (lambda value: value)
    )
    monkeypatch.setattr("ckanext.switzerland.logic.h.flash_success", lambda msg: None)

    _create_or_update_dataset(
        {"title": "new", "identifier": "new-id", "resources": []},
        {"user": "editor-user"},
    )

    assert captured["user"] == "editor-user"
    assert not captured["ignore_auth"]


def _patch_xml_import(monkeypatch, actions):
    class FakeHarvester:
        def _gen_new_name(self, title):
            return "generated-name"

    class FakePlugin:
        def update_package_schema(self):
            return {}

        def create_package_schema(self):
            return {}

    monkeypatch.setattr(
        "ckanext.switzerland.logic.SwissDCATRDFHarvester", FakeHarvester
    )
    monkeypatch.setattr(
        "ckanext.switzerland.logic.lib_plugins.lookup_package_plugin",
        lambda package_type: FakePlugin(),
    )
    monkeypatch.setattr(
        "ckanext.switzerland.logic.tk.get_action",
        lambda name: actions[name],
    )
    monkeypatch.setattr(
        "ckanext.switzerland.logic.tk.get_validator", lambda name: (lambda value: value)
    )


def test_xml_import_update_failure_does_not_create(monkeypatch):
    """A NotFound from package_update is not a missing dataset.

    Theme groups that do not exist raise NotFound from package auth. That
    used to fall through into package_create.
    """
    created = {}
    messages = []

    def by_identifier(context, data_dict):
        return {
            "name": "population-2026",
            "id": "pkg-id",
            "private": True,
            "resources": [],
        }

    def package_update(context, data_dict):
        raise NotFound("Group was not found")

    def package_create(context, data_dict):
        created["called"] = True
        return data_dict

    _patch_xml_import(
        monkeypatch,
        {
            "ogdch_dataset_by_identifier": by_identifier,
            "package_update": package_update,
            "package_create": package_create,
        },
    )
    monkeypatch.setattr(
        "ckanext.switzerland.logic.h.flash_error", lambda msg: messages.append(msg)
    )

    _create_or_update_dataset(
        {"title": "changed", "identifier": "population-2026", "resources": []},
        {"user": "editor-user"},
    )

    assert "called" not in created
    assert messages == ["Error importing dataset population-2026: Group was not found"]


def test_xml_import_create_not_authorized_is_flashed(monkeypatch):
    messages = []

    def by_identifier(context, data_dict):
        raise NotFound

    def package_create(context, data_dict):
        raise NotAuthorized("User editor-user not authorized to edit these groups")

    _patch_xml_import(
        monkeypatch,
        {
            "ogdch_dataset_by_identifier": by_identifier,
            "package_create": package_create,
        },
    )
    monkeypatch.setattr(
        "ckanext.switzerland.logic.h.flash_error", lambda msg: messages.append(msg)
    )

    _create_or_update_dataset(
        {"title": "new", "identifier": "new-id", "resources": []},
        {"user": "editor-user"},
    )

    assert messages == [
        "Not authorized to create or update a dataset from this import."
    ]


def test_xml_import_create_validation_error_is_flashed(monkeypatch):
    messages = []

    def by_identifier(context, data_dict):
        raise NotFound

    def package_create(context, data_dict):
        raise ValidationError({"name": ["That URL is already in use."]})

    _patch_xml_import(
        monkeypatch,
        {
            "ogdch_dataset_by_identifier": by_identifier,
            "package_create": package_create,
        },
    )
    monkeypatch.setattr(
        "ckanext.switzerland.logic.h.flash_error", lambda msg: messages.append(msg)
    )

    _create_or_update_dataset(
        {"title": "new", "identifier": "new-id", "resources": []},
        {"user": "editor-user"},
    )

    assert len(messages) == 1
    assert messages[0].startswith("Error importing dataset generated-name:")
    assert "That URL is already in use." in messages[0]


@pytest.mark.ckan_config("ckan.plugins", "ogdch")
@pytest.mark.usefixtures("with_plugins", "clean_db")
class TestXmlUploadAuth(object):
    def test_anonymous_action_is_denied(self, org_factory_org):
        with pytest.raises(tk.NotAuthorized):
            tk.get_action("ogdch_xml_upload")(
                {"user": ""},
                {"organization": org_factory_org["id"], "data": {}},
            )

    def test_empty_context_is_denied(self, org_factory_org):
        with pytest.raises(tk.NotAuthorized):
            tk.get_action("ogdch_xml_upload")(
                {},
                {"organization": org_factory_org["id"], "data": {}},
            )

    def test_non_member_is_denied(self, org_factory_org):
        stranger = factories.User()
        with pytest.raises(tk.NotAuthorized):
            tk.get_action("ogdch_xml_upload")(
                {"user": stranger["name"]},
                {"organization": org_factory_org["id"], "data": {}},
            )

    def test_editor_is_not_denied(self, org_factory_org):
        editor = factories.User()
        tk.get_action("organization_member_create")(
            {"ignore_auth": True},
            {
                "id": org_factory_org["id"],
                "username": editor["name"],
                "role": "editor",
            },
        )
        try:
            tk.get_action("ogdch_xml_upload")(
                {"user": editor["name"]},
                {"organization": org_factory_org["id"], "data": {}},
            )
        except tk.NotAuthorized:
            pytest.fail("organization editor was denied xml import")
        except Exception:
            # No file was uploaded, so the import stops after the auth check.
            pass


@pytest.fixture
def org_factory_org():
    return factories.Organization()


@pytest.mark.ckan_config("ckan.plugins", "ogdch")
@pytest.mark.usefixtures("with_plugins", "clean_db")
class TestAddUsersToGroupsAuth(object):
    def test_anonymous_post_is_denied(self, app):
        user = factories.User()
        group = factories.Group()
        url = url_for("api.action", logic_function="ogdch_add_users_to_groups", ver=3)
        app.post(
            url,
            json={"user_id": user["id"], "group_id": group["id"]},
            status=403,
        )
        assert user["id"] not in _member_ids(group["id"])

    def test_anonymous_get_is_rejected(self, app):
        user = factories.User()
        group = factories.Group()
        url = url_for(
            "api.action",
            logic_function="ogdch_add_users_to_groups",
            ver=3,
            user_id=user["id"],
            group_id=group["id"],
        )
        app.get(url, status=400)
        assert user["id"] not in _member_ids(group["id"])

    def test_regular_user_is_denied(self, app):
        user = factories.User()
        group = factories.Group()
        stranger = factories.UserWithToken()
        url = url_for("api.action", logic_function="ogdch_add_users_to_groups", ver=3)
        app.post(
            url,
            json={"user_id": user["id"], "group_id": group["id"]},
            headers={"Authorization": stranger["token"]},
            status=403,
        )
        assert user["id"] not in _member_ids(group["id"])

    def test_sysadmin_can_add_a_user(self, app):
        user = factories.User()
        group = factories.Group()
        admin = factories.SysadminWithToken()
        url = url_for("api.action", logic_function="ogdch_add_users_to_groups", ver=3)
        response = app.post(
            url,
            json={"user_id": user["id"], "group_id": group["id"]},
            headers={"Authorization": admin["token"]},
            status=200,
        )
        assert response.json["success"] is True
        assert user["id"] in _member_ids(group["id"])

    def test_new_user_is_still_added_to_groups(self):
        group = factories.Group()
        user = factories.User()
        assert user["id"] in _member_ids(group["id"])


YEARBOOK_FIXTURE = (
    Path(dcatapchharvest.__file__).parent / "tests" / "fixtures" / "1901.xml"
)
YEARBOOK_ORG = "bundesamt-fur-statistik-bfs"
THEME_GROUP = "gove"


def _organization(name):
    return tk.get_action("organization_create")(
        get_context(),
        {
            "name": name,
            "title": {"de": name, "fr": name, "it": name, "en": name},
            "political_level": "confederation",
        },
    )


def _theme_group():
    return tk.get_action("group_create")(
        get_context(),
        {
            "name": THEME_GROUP,
            "title": {
                "de": "Verwaltung",
                "fr": "Administration",
                "it": "Amministrazione",
                "en": "Government",
            },
        },
    )


def _editor(org):
    # Create the user after the theme group so registration adds them to it.
    editor = factories.User()
    tk.get_action("organization_member_create")(
        {"ignore_auth": True},
        {"id": org["id"], "username": editor["name"], "role": "editor"},
    )
    return editor


def _dataset(org_name, identifier, name, title_en):
    data = deepcopy(dataset_dict)
    data.update(
        {
            "owner_org": org_name,
            "identifier": identifier,
            "name": name,
            "title": {
                "de": "Vorher",
                "fr": "Avant",
                "en": title_en,
                "it": "Prima",
            },
        }
    )
    return tk.get_action("package_create")(get_context(), data)


def _yearbook_xml(identifier, title_de):
    org_name = identifier.split("@", 1)[1]
    xml = YEARBOOK_FIXTURE.read_text()
    xml = xml.replace(f"@{YEARBOOK_ORG}", f"@{org_name}")
    xml = xml.replace("Statistisches Jahrbuch der Schweiz 1901", title_de)
    return xml.encode()


def _other_org_xml(identifier, title_en):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
         xmlns:dcat="http://www.w3.org/ns/dcat#"
         xmlns:dct="http://purl.org/dc/terms/">
  <dcat:Dataset>
    <dct:identifier>{identifier}</dct:identifier>
    <dct:title xml:lang="en">{title_en}</dct:title>
    <dct:description xml:lang="en">Imported description</dct:description>
  </dcat:Dataset>
</rdf:RDF>
""".encode()


def _show(package_id):
    return tk.get_action("package_show")({"ignore_auth": True}, {"id": package_id})


def _localized(value, lang):
    if isinstance(value, str):
        value = json.loads(value) if value.startswith("{") else {"en": value}
    return value[lang]


def _csrf_token(client):
    page = client.get(url_for("organization.index"))
    match = re.search(r'<meta name="_csrf_token" content="([^"]+)"', page.body)
    assert match, "public organization page did not include a CSRF token"
    return match.group(1)


@pytest.mark.ckan_config("ckan.upload.dataset_xml.mimetypes", "*")
@pytest.mark.ckan_config("ckan.upload.dataset_xml.types", "*")
@pytest.mark.usefixtures("with_plugins", "clean_db", "clean_index")
class TestEditorXmlImport(object):
    def test_editor_form_updates_their_dataset(self, app, org):
        """An organisation editor imports DCAT XML through the upload form.

        The matched dataset in that organisation is updated, including the
        theme group from the file, and the activity is recorded as the editor.
        """
        _theme_group()
        editor = _editor(org)
        identifier = "346266@test-org"
        dataset = _dataset(org["name"], identifier, "yearbook-1901", "Original title")
        xml = _yearbook_xml(identifier, "Aktualisiertes Jahrbuch")

        client = app.test_client()
        response = client.post(
            url_for("ogdch_organization.xml_upload", name=org["name"]),
            data={
                "_csrf_token": _csrf_token(client),
                "file_upload": (io.BytesIO(xml), "yearbook.xml"),
            },
            extra_environ={"REMOTE_USER": editor["name"]},
            follow_redirects=False,
        )

        assert response.status_code == 302
        updated = _show(dataset["id"])
        assert _localized(updated["title"], "de") == "Aktualisiertes Jahrbuch"
        assert updated["name"] == "yearbook-1901"
        assert THEME_GROUP in [group["name"] for group in updated["groups"]]

        activities = tk.get_action("package_activity_list")(
            {"ignore_auth": True}, {"id": dataset["id"]}
        )
        changes = [
            activity
            for activity in activities
            if activity["activity_type"] == "changed package"
        ]
        assert changes[0]["user_id"] == editor["id"]

    def test_editor_form_does_not_change_another_organizations_dataset(
        self, app, org, monkeypatch
    ):
        _theme_group()
        editor = _editor(org)
        other = _organization("other-org")
        identifier = "shared@other-org"
        dataset = _dataset(other["name"], identifier, "other-dataset", "Original title")
        before_count = tk.get_action("package_search")(
            {"ignore_auth": True}, {"include_private": True, "rows": 0}
        )["count"]
        messages = []
        monkeypatch.setattr(
            "ckanext.switzerland.logic.h.flash_error",
            lambda message: messages.append(message),
        )

        client = app.test_client()
        response = client.post(
            url_for("ogdch_organization.xml_upload", name=org["name"]),
            data={
                "_csrf_token": _csrf_token(client),
                "file_upload": (
                    io.BytesIO(_other_org_xml(identifier, "Stolen title")),
                    "other.xml",
                ),
            },
            extra_environ={"REMOTE_USER": editor["name"]},
            follow_redirects=False,
        )

        assert response.status_code == 302
        assert messages == [
            "Not authorized to create or update a dataset from this import."
        ]
        assert _localized(_show(dataset["id"])["title"], "en") == "Original title"
        after_count = tk.get_action("package_search")(
            {"ignore_auth": True}, {"include_private": True, "rows": 0}
        )["count"]
        assert after_count == before_count


def _private_dataset(org):
    data = deepcopy(dataset_dict)
    data.update(
        {
            "owner_org": org["name"],
            "name": "draft-unpublished-x",
            "identifier": "draft-unpublished-x@test-org",
            "title": {
                "de": "DRAFT not yet published dataset",
                "fr": "DRAFT",
                "en": "DRAFT not yet published dataset",
                "it": "DRAFT",
            },
            "description": {
                "de": "VERIFY-PRIVATE-MARKER-5b1e",
                "fr": "VERIFY-PRIVATE-MARKER-5b1e",
                "en": "VERIFY-PRIVATE-MARKER-5b1e",
                "it": "VERIFY-PRIVATE-MARKER-5b1e",
            },
            "private": True,
        }
    )
    return tk.get_action("package_create")(get_context(), data)


@pytest.mark.ckan_config(
    "ckan.plugins",
    "ogdch ogdch_pkg ogdch_org ogdch_showcase ogdch_subscribe scheming_datasets "
    "fluent dcat activity",
)
@pytest.mark.usefixtures("with_plugins", "clean_db", "clean_index")
class TestPrivateDatasetApiVisibility(object):
    def _org_editor(self, org):
        editor = factories.UserWithToken()
        tk.get_action("organization_member_create")(
            {"ignore_auth": True},
            {"id": org["id"], "username": editor["name"], "role": "editor"},
        )
        return editor

    def test_anonymous_ogdch_package_show_hides_private_dataset(self, app, org):
        dataset = _private_dataset(org)
        url = url_for("api.action", logic_function="ogdch_package_show", ver=3)
        app.get(url, params={"id": dataset["id"]}, status=403)
        app.get(
            url_for("api.action", logic_function="package_show", ver=3),
            params={"id": dataset["id"]},
            status=403,
        )

    def test_anonymous_ogdch_package_show_still_returns_public_dataset(
        self, app, org, dataset
    ):
        url = url_for("api.action", logic_function="ogdch_package_show", ver=3)
        response = app.get(url, params={"id": dataset["id"]}, status=200)
        assert response.json["success"] is True
        assert response.json["result"]["name"] == dataset["name"]
        assert response.json["result"]["private"] is False

    def test_org_editor_ogdch_package_show_can_read_private_dataset(self, app, org):
        dataset = _private_dataset(org)
        editor = self._org_editor(org)
        url = url_for("api.action", logic_function="ogdch_package_show", ver=3)
        response = app.get(
            url,
            params={"id": dataset["id"]},
            headers={"Authorization": editor["token"]},
            status=200,
        )
        assert response.json["success"] is True
        assert response.json["result"]["private"] is True
        assert "VERIFY-PRIVATE-MARKER-5b1e" in str(
            response.json["result"]["description"]
        )

    def test_anonymous_ogdch_dataset_by_identifier_hides_private_dataset(
        self, app, org
    ):
        dataset = _private_dataset(org)
        url = url_for(
            "api.action", logic_function="ogdch_dataset_by_identifier", ver=3
        )
        app.get(
            url,
            params={
                "identifier": dataset["identifier"],
                "include_private": True,
            },
            status=404,
        )

    def test_org_editor_ogdch_dataset_by_identifier_finds_private_dataset(
        self, app, org
    ):
        dataset = _private_dataset(org)
        editor = self._org_editor(org)
        url = url_for(
            "api.action", logic_function="ogdch_dataset_by_identifier", ver=3
        )
        response = app.get(
            url,
            params={
                "identifier": dataset["identifier"],
                "include_private": True,
            },
            headers={"Authorization": editor["token"]},
            status=200,
        )
        assert response.json["success"] is True
        assert response.json["result"]["id"] == dataset["id"]
        assert response.json["result"]["private"] is True

    def test_anonymous_ogdch_dataset_terms_of_use_hides_private_dataset(
        self, app, org
    ):
        dataset = _private_dataset(org)
        url = url_for(
            "api.action", logic_function="ogdch_dataset_terms_of_use", ver=3
        )
        app.get(url, params={"id": dataset["id"]}, status=403)

    def test_anonymous_ogdch_showcase_search_hides_private_packages(
        self, app, org, groups, showcases
    ):
        _private_dataset(org)
        url = url_for("api.action", logic_function="ogdch_showcase_search", ver=3)

        # A caller's fq used to be appended so "dataset_type:dataset OR"
        # widened the search to every package. The type filter is now AND-ed.
        widened = app.get(
            url,
            params={
                "include_private": True,
                "fq": "dataset_type:dataset OR *:*",
                "rows": 1000,
            },
            status=200,
        )
        results = widened.json["result"]["results"]
        names = {item["name"] for item in results}
        assert "draft-unpublished-x" not in names
        assert "private-showcase" not in names
        assert all(item.get("type") == "showcase" for item in results)

        private_showcases = app.get(
            url,
            params={"include_private": True, "rows": 1000},
            status=200,
        )
        showcase_names = {
            item["name"] for item in private_showcases.json["result"]["results"]
        }
        assert "private-showcase" not in showcase_names
        assert "animal-diseases" in showcase_names
