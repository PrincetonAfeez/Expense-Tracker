"""Root URL configuration for the expense platform."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from apps.core import views
from apps.core.api import api_router, openapi_schema, support_expense_timeline
from apps.core.api_plg import accept_invitation, assistant_ask, inbound_email
from apps.core import api_depth

urlpatterns = [
    path("admin/", admin.site.urls),
    path("login/", auth_views.LoginView.as_view(template_name="registration/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    # Self-service password reset: email-delivered, single-use, time-limited token.
    path(
        "password-reset/",
        auth_views.PasswordResetView.as_view(template_name="registration/password_reset_form.html"),
        name="password_reset",
    ),
    path(
        "password-reset/done/",
        auth_views.PasswordResetDoneView.as_view(template_name="registration/password_reset_done.html"),
        name="password_reset_done",
    ),
    path(
        "reset/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(template_name="registration/password_reset_confirm.html"),
        name="password_reset_confirm",
    ),
    path(
        "reset/done/",
        auth_views.PasswordResetCompleteView.as_view(template_name="registration/password_reset_complete.html"),
        name="password_reset_complete",
    ),
    path("terms/", views.terms, name="terms"),
    path("privacy/", views.privacy, name="privacy"),
    path("", views.dashboard, name="dashboard"),
    path("expenses/new/", views.expense_create, name="expense_create"),
    path("expenses/<int:pk>/", views.expense_detail, name="expense_detail"),
    path("expenses/<int:pk>/edit/", views.expense_edit, name="expense_edit"),
    path("groups/<int:pk>/", views.group_detail, name="group_detail"),
    path("business/approvals/", views.approval_queue, name="approval_queue"),
    path("expenses/split-preview/", views.split_preview, name="split_preview"),
    path("healthz/", views.healthz, name="healthz"),
    path("readyz/", views.readyz, name="readyz"),
    path("signup/", views.signup, name="signup"),
    path("sso/login/", views.sso_login, name="sso_login"),
    path("invitations/<str:token>/accept/", views.accept_invitation_web, name="accept_invitation_web"),
    path("capture/", views.mobile_capture, name="mobile_capture"),
    path("manifest.webmanifest", views.pwa_manifest, name="pwa_manifest"),
    path("sw.js", views.pwa_service_worker, name="pwa_service_worker"),
    path("api/v1/schema/", openapi_schema, name="openapi_schema"),
    path("api/v1/support/expenses/<int:pk>/timeline/", support_expense_timeline, name="support_expense_timeline"),
    path("api/v1/invitations/accept/", accept_invitation, name="api_accept_invitation"),
    path("api/v1/inbound-email/", inbound_email, name="api_inbound_email"),
    path("api/v1/assistant/ask/", assistant_ask, name="api_assistant_ask"),
    path("api/v1/contexts/<int:pk>/ap-agent/", api_depth.run_ap_agent, name="api_ap_agent"),
    path("api/v1/contexts/<int:pk>/forecast/", api_depth.forecast, name="api_forecast"),
    path("api/v1/contexts/<int:pk>/lock-period/", api_depth.lock_period, name="api_lock_period"),
    path("api/v1/organizations/<int:pk>/consolidated/", api_depth.consolidated, name="api_consolidated"),
    path("api/v1/organizations/<int:pk>/delete/", api_depth.tombstone_organization, name="api_org_delete"),
    path("api/v1/me/referral/", api_depth.my_referral, name="api_my_referral"),
    path("api/v1/me/export/", api_depth.gdpr_export, name="api_gdpr_export"),
    path("api/v1/me/delete/", api_depth.gdpr_delete, name="api_gdpr_delete"),
    path("api/v1/activation/funnel/", api_depth.activation_funnel, name="api_activation_funnel"),
    path("api/v1/guest-settle/", api_depth.create_guest_settle, name="api_create_guest_settle"),
    path("settle/<str:token>/", views.guest_settle, name="guest_settle"),
    path("media/<path:path>", views.serve_media, name="serve_media"),
    path("api/v1/", include(api_router.urls)),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
