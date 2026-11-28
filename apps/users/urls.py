from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

app_name = 'users'

urlpatterns = [
    path('register/', views.register_view, name='register'),
    path('login/', views.login_view, name='login'),
    path('oidc/login/', views.oidc_login, name='oidc_login'),
    path('oidc/callback/', views.oidc_callback, name='oidc_callback'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('dashboard/', views.dashboard_view, name='dashboard'),
    path('profile/', views.profile_view, name='profile'),
    path('admin-conference/', views.admin_conference_view, name='admin_conference'),
]
