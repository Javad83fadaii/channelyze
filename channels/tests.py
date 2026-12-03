"""Model and search tests for the channels app."""

from unittest.mock import patch

from django.db import IntegrityError, connection, transaction
from django.test import TestCase
from django.utils import timezone

from .fts import create_fts_schema, fts5_available, search_posts
from .models import AdminHandle, Channel, Post, SavedFilter


class ChannelModelTests(TestCase):
    def test_minimal_channel_and_optional_values(self):
        channel = Channel.objects.create(channel_id="demo_channel", name="کانال نمونه")
        self.assertIsNone(channel.members)
        self.assertIsNone(channel.view_rate)
        self.assertIsNone(channel.view_percent)
        self.assertIsNone(channel.avg_views_old)
        self.assertEqual(channel.name_norm, "")
        self.assertEqual(channel.bio_norm, "")
        self.assertEqual(str(channel), "کانال نمونه")

    def test_channel_id_must_be_unique(self):
        Channel.objects.create(channel_id="duplicate")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Channel.objects.create(channel_id="duplicate")

    def test_status_accepts_known_values(self):
        channel = Channel.objects.create(
            channel_id="low_activity",
            status=Channel.Status.LOW_ACTIVITY,
        )
        channel.refresh_from_db()
        self.assertEqual(channel.status, "low_activity")


class PostModelTests(TestCase):
    def setUp(self):
        self.channel = Channel.objects.create(channel_id="post_channel")

    def test_defaults(self):
        post = Post.objects.create(
            channel=self.channel,
            post_id="10",
            kind=Post.Kind.LATEST,
            published_at=timezone.now(),
        )
        self.assertEqual(post.views, 0)
        self.assertFalse(post.is_forwarded)
        self.assertEqual(post.text, "")
        self.assertEqual(str(post), "post_channel #10")

    def test_same_post_can_be_latest_and_older(self):
        Post.objects.create(channel=self.channel, post_id="10", kind=Post.Kind.LATEST)
        Post.objects.create(channel=self.channel, post_id="10", kind=Post.Kind.OLDER)
        self.assertEqual(self.channel.posts.count(), 2)

    def test_duplicate_post_in_same_kind_is_rejected(self):
        Post.objects.create(channel=self.channel, post_id="10", kind=Post.Kind.LATEST)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Post.objects.create(channel=self.channel, post_id="10", kind=Post.Kind.LATEST)

    def test_posts_are_deleted_with_channel(self):
        Post.objects.create(channel=self.channel, post_id="10", kind=Post.Kind.LATEST)
        self.channel.delete()
        self.assertEqual(Post.objects.count(), 0)


class AdminHandleTests(TestCase):
    def test_default_status_and_relation(self):
        channel = Channel.objects.create(channel_id="admin_channel")
        handle = AdminHandle.objects.create(handle="@some_admin")
        self.assertEqual(handle.status, AdminHandle.Status.SUSPECTED)
        handle.channels.add(channel)
        self.assertEqual(list(channel.admin_handles.all()), [handle])

    def test_handle_is_unique(self):
        AdminHandle.objects.create(handle="@same")
        with self.assertRaises(IntegrityError), transaction.atomic():
            AdminHandle.objects.create(handle="@same")


class SavedFilterTests(TestCase):
    def test_filters_are_stored_as_json(self):
        saved = SavedFilter.objects.create(
            name="فروشگاهی‌های بزرگ",
            filters={"category": "فروشگاهی/تجاری", "min_members": 1000},
        )
        saved.refresh_from_db()
        self.assertEqual(saved.filters["min_members"], 1000)
        self.assertEqual(saved.filters["category"], "فروشگاهی/تجاری")


class IndexTests(TestCase):
    """The indexes required for filtering must exist in the database."""

    def _constraints(self, model):
        with connection.cursor() as cursor:
            return connection.introspection.get_constraints(cursor, model._meta.db_table)

    def test_channel_indexes(self):
        constraints = self._constraints(Channel)
        for name in (
            "ch_members_idx",
            "ch_view_percent_idx",
            "ch_view_rate_idx",
            "ch_status_idx",
            "ch_name_norm_idx",
            "ch_bio_norm_idx",
        ):
            self.assertIn(name, constraints)

    def test_post_text_norm_index(self):
        self.assertIn("pt_text_norm_idx", self._constraints(Post))


class FtsSchemaTests(TestCase):
    """The FTS migration must not break SQLite builds without FTS5."""

    def test_create_returns_false_when_fts5_is_missing(self):
        with patch("channels.fts.fts5_supported", return_value=False):
            self.assertFalse(create_fts_schema(connection))

    def test_like_fallback_when_fts_table_is_missing(self):
        channel = Channel.objects.create(channel_id="no_fts_table")
        post = Post.objects.create(
            channel=channel,
            post_id="1",
            text_norm="آموزش آنلاین",
            kind=Post.Kind.LATEST,
        )
        with patch("channels.fts.fts_table_exists", return_value=False):
            self.assertEqual(list(search_posts("آموزش")), [post])


class PostSearchTests(TestCase):
    def setUp(self):
        self.channel = Channel.objects.create(channel_id="search_channel")
        self.post = Post.objects.create(
            channel=self.channel,
            post_id="1",
            text="آموزش آنلاین خیاطی",
            text_norm="آموزش آنلاین خیاطی",
            kind=Post.Kind.LATEST,
        )
        self.other = Post.objects.create(
            channel=self.channel,
            post_id="2",
            text="فروش لباس",
            text_norm="فروش لباس",
            kind=Post.Kind.OLDER,
        )

    def test_like_fallback_when_fts5_is_missing(self):
        with patch("channels.fts.fts5_available", return_value=False):
            results = list(search_posts("آموزش"))
        self.assertEqual(results, [self.post])

    def test_empty_term_returns_everything(self):
        self.assertEqual(search_posts("  ").count(), 2)

    def test_search_never_raises_for_odd_input(self):
        for term in ['"', "(", "AND OR", "*"]:
            with patch("channels.fts.fts5_available", return_value=False):
                search_posts(term).count()

    @staticmethod
    def _fts_ready():
        return fts5_available()

    def test_fts_search_updates_and_deletes(self):
        if not self._fts_ready():
            self.skipTest("این نسخه SQLite از FTS5 پشتیبانی نمی‌کند")
        self.assertEqual(list(search_posts("آموزش")), [self.post])

        self.post.text_norm = "خرید کیف چرمی"
        self.post.save()
        self.assertEqual(list(search_posts("آموزش")), [])
        self.assertEqual(list(search_posts("کیف")), [self.post])

        self.post.delete()
        self.assertEqual(list(search_posts("کیف")), [])
