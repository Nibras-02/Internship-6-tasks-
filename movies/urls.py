from django.urls import path

from . import dashboard, payment_views, views

urlpatterns = [
    path("", views.movie_list, name="movie_list"),
    path("about/", views.about, name="about"),
    path("movies/<int:pk>/", views.movie_detail, name="movie_detail"),
    path("movies/<int:pk>/review/", views.edit_review, name="edit_review"),
    path("reviews/<int:pk>/report/", views.report_review, name="report_review"),
    path("dashboard/", dashboard.dashboard, name="dashboard"),
    path("dashboard/export/", dashboard.export_csv, name="export_csv"),
    path("accounts/signup/", views.signup, name="signup"),
    path("shows/<int:show_id>/book/", views.book_show, name="book_show"),
    path("shows/<int:show_id>/seats/", views.seat_status, name="seat_status"),
    path("shows/<int:show_id>/checkout/", views.checkout, name="checkout"),
    path("shows/<int:show_id>/release/", views.release_hold, name="release_hold"),
    path("profile/", payment_views.profile, name="profile"),
    path("payments/webhook/", payment_views.payment_webhook, name="payment_webhook"),
    path("payments/<int:payment_id>/pay/", payment_views.payment_pay, name="payment_pay"),
    path("payments/<int:payment_id>/verify/", payment_views.payment_verify, name="payment_verify"),
    path("payments/<int:payment_id>/failed/", payment_views.payment_failed, name="payment_failed"),
    path("payments/<int:payment_id>/success/", payment_views.payment_success, name="payment_success"),
    path("payments/<int:payment_id>/cancel/", payment_views.payment_cancel, name="payment_cancel"),
    path("payments/<int:payment_id>/retry/", payment_views.payment_retry, name="payment_retry"),
    path("bookings/", views.booking_history, name="booking_history"),
    path("bookings/<str:reference>/ticket/", views.download_ticket, name="download_ticket"),
    path("bookings/<str:reference>/cancel/", views.cancel_my_booking, name="cancel_my_booking"),
    path("tickets/verify/<str:token>/", views.verify_ticket, name="verify_ticket"),
    path("tickets/verify/<str:token>/enter/", views.check_in_ticket, name="check_in_ticket"),
]
