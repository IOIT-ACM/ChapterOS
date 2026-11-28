from unittest import mock
from urllib.parse import parse_qs, urlparse

from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.django_client import OAuth
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.http import HttpResponseRedirect
from django.test import TestCase, override_settings

User = get_user_model()


class FakeClerk:
    """Stands in for the Authlib client: no network, scripted claims."""

    def __init__(self, claims=None, error=None):
        self.claims = claims or {}
        self.error = error
        self.redirect_kwargs = None

    def authorize_redirect(self, request, redirect_uri, **kwargs):
        self.redirect_kwargs = {"redirect_uri": redirect_uri, **kwargs}
        return HttpResponseRedirect("https://clerk.example.test/oauth/authorize")

    def authorize_access_token(self, request):
        if self.error:
            raise self.error
        return {"userinfo": self.claims}

    def userinfo(self, token):
        return self.claims


def claims(sub="user_1", email="member@example.com", verified=True, **extra):
    return {"sub": sub, "email": email, "email_verified": verified, **extra}


@override_settings(ALLOWED_HOSTS=["testserver"])
class ClerkSignInTests(TestCase):
    def use(self, clerk):
        patcher = mock.patch("apps.users.oidc.client", return_value=clerk)
        patcher.start()
        self.addCleanup(patcher.stop)
        return clerk

    def signed_in_user(self):
        user_id = self.client.session.get("_auth_user_id")
        return User.objects.get(pk=user_id) if user_id else None

    def test_login_page_without_clerk_says_unavailable(self):
        self.use(None)
        page = self.client.get("/accounts/login/")
        self.assertContains(page, "temporarily unavailable")
        self.assertNotContains(page, 'type="password"')

    def test_login_page_offers_the_clerk_button(self):
        self.use(FakeClerk())
        page = self.client.get("/accounts/login/?next=/events/")
        self.assertContains(page, "Sign in with IOIT ACM Platforms")
        self.assertContains(page, "/accounts/oidc/login/?choose=1&amp;next=/events/")

    def test_choose_asks_clerk_for_its_sign_in_screen_and_keeps_a_local_next(self):
        clerk = self.use(FakeClerk())
        resp = self.client.get("/accounts/oidc/login/?choose=1&next=/events/")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(clerk.redirect_kwargs["prompt"], "login")
        self.assertEqual(
            clerk.redirect_kwargs["redirect_uri"], "http://testserver/accounts/oidc/callback/"
        )
        self.assertEqual(self.client.session["oidc_next"], "/events/")

    def test_an_external_next_is_ignored(self):
        clerk = self.use(FakeClerk())
        self.client.get("/accounts/oidc/login/?next=https://evil.example/")
        self.assertNotIn("prompt", clerk.redirect_kwargs)
        self.assertNotIn("oidc_next", self.client.session)

    def test_existing_member_is_matched_by_email_and_keeps_their_groups(self):
        member = User.objects.create_user("krushi", "Member@Example.com", "old-password")
        member.groups.add(Group.objects.get_or_create(name="Core")[0])
        self.use(FakeClerk(claims(email="member@example.com")))

        resp = self.client.get("/accounts/oidc/callback/")

        self.assertRedirects(resp, "/accounts/dashboard/", fetch_redirect_response=False)
        self.assertEqual(self.signed_in_user(), member)
        member.refresh_from_db()
        self.assertEqual(member.idp_subject, "user_1")
        self.assertEqual(list(member.groups.values_list("name", flat=True)), ["Core"])

    def test_new_person_becomes_a_visitor_without_a_password(self):
        self.use(FakeClerk(claims(email="new.person@example.com", name="New Person")))
        self.client.get("/accounts/oidc/callback/")

        user = self.signed_in_user()
        self.assertEqual(user.username, "new.person")
        self.assertEqual(user.full_name, "New Person")
        self.assertFalse(user.has_usable_password())
        self.assertEqual(list(user.groups.values_list("name", flat=True)), ["Visitor"])

    def test_linked_account_is_found_by_clerk_id_and_email_follows_clerk(self):
        member = User.objects.create_user("vipul", "old@example.com", "x")
        member.idp_subject = "user_1"
        member.save()
        self.use(FakeClerk(claims(email="new@example.com")))

        self.client.get("/accounts/oidc/callback/")

        self.assertEqual(self.signed_in_user(), member)
        member.refresh_from_db()
        self.assertEqual(member.email, "new@example.com")

    def test_email_already_linked_to_another_identity_is_refused(self):
        other = User.objects.create_user("other", "member@example.com", "x")
        other.idp_subject = "user_other"
        other.save()
        self.use(FakeClerk(claims(sub="user_1", email="member@example.com")))

        resp = self.client.get("/accounts/oidc/callback/")

        self.assertRedirects(resp, "/accounts/login/", fetch_redirect_response=False)
        self.assertIsNone(self.signed_in_user())

    def test_unverified_email_is_refused(self):
        self.use(FakeClerk(claims(verified=False)))
        self.client.get("/accounts/oidc/callback/")
        self.assertIsNone(self.signed_in_user())
        self.assertFalse(User.objects.filter(email="member@example.com").exists())

    def test_disabled_account_is_refused(self):
        User.objects.create_user("gone", "member@example.com", "x", is_active=False)
        self.use(FakeClerk(claims()))
        self.client.get("/accounts/oidc/callback/")
        self.assertIsNone(self.signed_in_user())

    def test_clerk_errors_send_people_back_to_sign_in(self):
        self.use(FakeClerk(error=OAuthError(error="access_denied")))
        resp = self.client.get("/accounts/oidc/callback/")
        self.assertRedirects(resp, "/accounts/login/", fetch_redirect_response=False)
        self.assertIsNone(self.signed_in_user())

    def test_sign_in_returns_to_the_page_that_asked(self):
        self.use(FakeClerk(claims()))
        self.client.get("/accounts/oidc/login/?next=/events/")
        resp = self.client.get("/accounts/oidc/callback/")
        self.assertRedirects(resp, "/events/", fetch_redirect_response=False)

    def test_register_opens_clerk_sign_up_and_comes_back_to_sign_in(self):
        self.use(FakeClerk())
        resp = self.client.get("/accounts/register/")
        self.assertEqual(
            resp["Location"],
            "https://accounts.auth.ioit.acm.org/sign-up"
            "?redirect_url=http%3A%2F%2Ftestserver%2Faccounts%2Foidc%2Flogin%2F",
        )

    def test_django_admin_signs_in_through_clerk(self):
        resp = self.client.get("/admin/login/?next=/admin/users/customuser/")
        self.assertEqual(
            resp["Location"], "/accounts/login/?next=%2Fadmin%2Fusers%2Fcustomuser%2F"
        )
        self.assertEqual(self.client.post("/admin/login/").status_code, 302)

    def test_profile_form_no_longer_edits_email(self):
        user = User.objects.create_user("m", "member@example.com", "x")
        self.client.force_login(user)
        page = self.client.get("/accounts/profile/")
        self.assertNotContains(page, 'name="email"')
        self.assertContains(page, "member@example.com")


class RealClientTests(TestCase):
    """The real Authlib client sends PKCE and, when asked, prompt=login."""

    def test_authorize_url_has_pkce_and_prompt(self):
        oauth = OAuth()
        oauth.register(
            "clerk",
            client_id="test-client",
            client_secret="test-secret",
            authorize_url="https://clerk.example.test/oauth/authorize",
            access_token_url="https://clerk.example.test/oauth/token",
            client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"},
        )
        with mock.patch("apps.users.oidc.client", return_value=oauth.create_client("clerk")):
            resp = self.client.get("/accounts/oidc/login/?choose=1")
        query = parse_qs(urlparse(resp["Location"]).query)
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertIn("code_challenge", query)
        self.assertEqual(query["prompt"], ["login"])
        self.assertEqual(query["scope"], ["openid email profile"])
