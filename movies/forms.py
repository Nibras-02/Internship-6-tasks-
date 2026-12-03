"""The search / filter / sort form. It also validates everything typed in the URL."""
from django import forms

from .models import City, Genre, Language, Theater

TIMING_CHOICES = [
    ("", "Any time"),
    ("morning", "Morning (6 AM - 12 PM)"),
    ("afternoon", "Afternoon (12 - 5 PM)"),
    ("evening", "Evening (5 - 9 PM)"),
    ("night", "Night (9 PM - 6 AM)"),
]

SORT_CHOICES = [
    ("popularity", "Popularity"),
    ("newest", "Newest releases"),
    ("rating", "Rating"),
    ("price_low", "Ticket price: low to high"),
    ("price_high", "Ticket price: high to low"),
]


class DateInput(forms.DateInput):
    input_type = "date"


class MovieFilterForm(forms.Form):
    q = forms.CharField(label="Search title", required=False, max_length=200)
    genre = forms.ModelChoiceField(Genre.objects.all(), required=False, empty_label="All genres")
    language = forms.ModelChoiceField(Language.objects.all(), required=False, empty_label="All languages")
    city = forms.ModelChoiceField(City.objects.all(), required=False, empty_label="All cities")
    theater = forms.ModelChoiceField(
        Theater.objects.select_related("city"), required=False, empty_label="All theaters"
    )
    released_from = forms.DateField(label="Released from", required=False, widget=DateInput)
    released_to = forms.DateField(label="Released to", required=False, widget=DateInput)
    min_rating = forms.DecimalField(label="Minimum rating", required=False, min_value=0, max_value=10)
    show_date = forms.DateField(label="Show date", required=False, widget=DateInput)
    timing = forms.ChoiceField(label="Show timing", choices=TIMING_CHOICES, required=False)
    sort = forms.ChoiceField(label="Sort by", choices=SORT_CHOICES, required=False)
