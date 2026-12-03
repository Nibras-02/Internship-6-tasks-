from django.contrib.auth import login
from django.contrib.auth.forms import UserCreationForm
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render

from .forms import MovieFilterForm
from .models import Movie, MovieView
from .services import matching_shows, recommend_movies, search_movies

MOVIES_PER_PAGE = 8


def movie_list(request):
    form = MovieFilterForm(request.GET)
    form.is_valid()  # invalid values are left out of cleaned_data and shown as errors
    paginator = Paginator(search_movies(form.cleaned_data), MOVIES_PER_PAGE)
    page = paginator.get_page(request.GET.get("page"))

    # Keep the filters in the pagination links.
    params = request.GET.copy()
    params.pop("page", None)
    context = {"form": form, "page": page, "query": params.urlencode()}

    # JavaScript asks for just the results area when a filter changes.
    if request.headers.get("x-requested-with") == "fetch":
        return render(request, "movies/partials/results.html", context)

    context["recommended"] = recommend_movies(request.user)
    return render(request, "movies/movie_list.html", context)


def movie_detail(request, pk):
    movie = get_object_or_404(Movie.objects.select_related("language").prefetch_related("genres"), pk=pk)
    if request.user.is_authenticated:
        # One row per user and movie; saving again refreshes viewed_at.
        MovieView.objects.update_or_create(user=request.user, movie=movie)
    shows = (
        matching_shows({})
        .filter(movie=movie)
        .select_related("screen__theater__city")
        .order_by("start_time")[:30]
    )
    return render(request, "movies/movie_detail.html", {"movie": movie, "shows": shows})


def signup(request):
    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.save())
        return redirect("movie_list")
    return render(request, "registration/signup.html", {"form": form})
