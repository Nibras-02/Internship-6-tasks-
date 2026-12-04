"""Tests for the live-site setup."""
import os
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase

from config.database import postgres_from_url

from .models import Movie, Screen
from .reviews import has_watched
from .test_movies import ImportExtrasTests


class DatabaseAddressTests(TestCase):
    def test_postgres_address_is_split_correctly(self):
        db = postgres_from_url("postgresql://me:p%40ss@host.example:5432/shop?sslmode=require")
        self.assertEqual((db["USER"], db["PASSWORD"], db["HOST"], db["PORT"], db["NAME"]),
                         ("me", "p@ss", "host.example", 5432, "shop"))
        self.assertEqual(db["OPTIONS"], {"sslmode": "require"})


class SetupLiveTests(TestCase):
    def run_setup(self):
        fake = ImportExtrasTests().fake_get
        env = {"ADMIN_USERNAME": "boss", "ADMIN_PASSWORD": "Long-test-pass-1", "DEMO_PASSWORD": "Long-test-pass-2"}
        with mock.patch.dict(os.environ, env), mock.patch("movies.tmdb.get", side_effect=fake):
            call_command("setup_live", stdout=StringIO(), stderr=StringIO())

    def test_creates_everything_once(self):
        self.run_setup()
        self.run_setup()
        self.assertEqual((Screen.objects.count(), Movie.objects.count()), (14, 1))
        self.assertTrue(User.objects.get(username="boss").is_superuser)
        viewer = User.objects.get(username="demo_viewer")
        self.assertFalse(viewer.is_superuser)
        self.assertTrue(has_watched(viewer, Movie.objects.get()))

    def test_without_passwords_no_accounts_are_created(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch("movies.tmdb.get", side_effect=ImportExtrasTests().fake_get):
            call_command("setup_live", stdout=StringIO(), stderr=StringIO())
        self.assertFalse(User.objects.exists())
