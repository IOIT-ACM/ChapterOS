import logging
import re
from urllib.parse import urlencode

from authlib.integrations.base_client.errors import OAuthError
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.models import Group
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from . import oidc
from .forms import UserProfileForm

logger = logging.getLogger(__name__)

def is_in_group(user, group_name):
    return user.groups.filter(name=group_name).exists()

def is_admin(user):
    return user.is_authenticated and is_in_group(user, 'Admin')

def login_view(request):
    """The sign in page: one button that goes to the chapter's Clerk account."""
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)
    return render(request, 'users/login.html', {
        'sign_in_available': oidc.client() is not None,
        'next': request.GET.get('next', ''),
    })


def oidc_login(request):
    """Send the browser to Clerk. `?choose=1` shows Clerk's sign in screen even
    when someone is already signed in there, so they can use another account."""
    clerk = oidc.client()
    if clerk is None:
        messages.error(request, 'Sign in is not available right now.')
        return redirect('users:login')
    next_url = request.GET.get('next')
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        request.session['oidc_next'] = next_url
    redirect_uri = request.build_absolute_uri(reverse('users:oidc_callback'))
    extra = {'prompt': 'login'} if request.GET.get('choose') == '1' else {}
    return clerk.authorize_redirect(request, redirect_uri, **extra)


def oidc_callback(request):
    clerk = oidc.client()
    if clerk is None:
        return redirect('users:login')
    try:
        # Exchanges the code and verifies the ID token (signature, issuer,
        # audience, expiry and nonce).
        token = clerk.authorize_access_token(request)
    except OAuthError as e:
        logger.warning('Clerk sign in failed: %s', e)
        messages.error(request, 'Sign in failed, please try again.')
        return redirect('users:login')

    claims = token.get('userinfo') or clerk.userinfo(token=token)
    subject = claims.get('sub')
    email = (claims.get('email') or '').strip().lower()
    if not subject or not email or not claims.get('email_verified'):
        messages.error(request, 'Your IOIT ACM Platforms account needs a verified email to sign in.')
        return redirect('users:login')

    name = (claims.get('name') or ' '.join(
        part for part in (claims.get('given_name'), claims.get('family_name')) if part
    )).strip()
    user, created = find_or_create_user(subject, email, name)
    if user is None:
        messages.error(request, 'This email is linked to another account. Contact the webmaster.')
        return redirect('users:login')
    if not user.is_active:
        messages.error(request, 'This account has been disabled.')
        return redirect('users:login')

    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    if created:
        messages.success(request, 'Welcome! Your account is pending approval by an admin.')
    return redirect(request.session.pop('oidc_next', None) or settings.LOGIN_REDIRECT_URL)


def find_or_create_user(subject, email, name):
    """Returns (user, created), or (None, False) when the email belongs to an
    account that is already linked to a different Clerk identity.

    Order: by Clerk id; then, for accounts from before Clerk, by email (linking
    the Clerk id from then on); otherwise a new account in the Visitor group,
    pending approval like a self registration used to be.
    """
    User = get_user_model()
    user = User.objects.filter(idp_subject=subject).first()
    if user is None:
        user = User.objects.filter(email__iexact=email).first()
        if user is not None:
            if user.idp_subject:
                logger.warning('Clerk sign in refused: email already linked to another identity')
                return None, False
            user.idp_subject = subject
            user.save(update_fields=['idp_subject'])
        else:
            user = User(
                username=unique_username(email),
                email=email,
                full_name=name,
                idp_subject=subject,
            )
            user.set_unusable_password()
            user.save()
            user.groups.add(Group.objects.get_or_create(name='Visitor')[0])
            return user, True

    # Clerk owns the email, so keep it in step.
    if user.email != email:
        user.email = email
        user.save(update_fields=['email'])
    return user, False


def unique_username(email):
    User = get_user_model()
    base = re.sub(r'[^\w.@+-]', '', email.split('@')[0])[:140] or 'member'
    candidate, n = base, 1
    while User.objects.filter(username__iexact=candidate).exists():
        n += 1
        candidate = f'{base}{n}'
    return candidate


def register_view(request):
    """New members create their account on Clerk's sign up page, which sends
    them back here to sign in."""
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)
    if oidc.client() is None:
        messages.error(request, 'Sign up is not available right now.')
        return redirect('users:login')
    return_to = request.build_absolute_uri(reverse('users:oidc_login'))
    return redirect(f"{oidc.signup_url()}?{urlencode({'redirect_url': return_to})}")


def admin_login_redirect(request):
    """Django admin signs in through Clerk too; staff land back on the admin."""
    target = reverse('users:login')
    next_url = request.GET.get('next') or reverse('admin:index')
    return redirect(f"{target}?{urlencode({'next': next_url})}")


@login_required
def dashboard_view(request):
    return render(request, 'users/dashboard.html')


@user_passes_test(is_admin, login_url='users:dashboard')
def admin_conference_view(request):
    return render(request, 'users/admin_conference.html')

@login_required
def profile_view(request):
    if request.method == 'POST':
        form = UserProfileForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, 'Your profile has been updated successfully.')
            return redirect('users:profile')
    else:
        form = UserProfileForm(instance=request.user)
    
    context = {
        'form': form
    }
    return render(request, 'users/profile.html', context)