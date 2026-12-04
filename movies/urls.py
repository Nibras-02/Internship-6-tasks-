from django.urls import path

from . import views

urlpatterns = [
    path("", views.movie_list, name="movie_list"),
    path("about/", views.about, name="about"),
    path("movies/<int:pk>/", views.movie_detail, name="movie_detail"),
    path("accounts/signup/", views.signup, name="signup"),
    path("shows/<int:show_id>/book/", views.book_show, name="book_show"),
    path("bookings/", views.booking_history, name="booking_history"),
    path("bookings/<str:reference>/ticket/", views.download_ticket, name="download_ticket"),
    path("tickets/verify/<str:token>/", views.verify_ticket, name="verify_ticket"),
]
