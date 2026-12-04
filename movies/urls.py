from django.urls import path

from . import dashboard, views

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
    path("bookings/", views.booking_history, name="booking_history"),
    path("bookings/<str:reference>/ticket/", views.download_ticket, name="download_ticket"),
    path("tickets/verify/<str:token>/", views.verify_ticket, name="verify_ticket"),
]
