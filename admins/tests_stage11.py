"""Stage 11 tests: admin quality, unlikely confidence and blocklist."""

from __future__ import annotations

from django.http import QueryDict
from django.test import TestCase
from django.urls import reverse

from categories.models import Category, ChannelCategory
from channels.admin_extraction import extract_admins, extract_handles
from channels.models import (
    AdminBlocklist,
    AdminHandle,
    Channel,
    ChannelAdmin,
)

from .filters import filtered_admins, parse_filters, run_query


def query(**params) -> QueryDict:
    qd = QueryDict(mutable=True)
    for key, value in params.items():
        if isinstance(value, (list, tuple)):
            qd.setlist(key, [str(item) for item in value])
        else:
            qd[key] = str(value)
    return qd


class ConfidenceRuleTests(TestCase):
    def test_own_channel_name_is_unlikely(self):
        candidates = {
            item.handle: item
            for item in extract_handles(
                "@shahrosanaat_ad\n@unrelated_user", "shahrosanaat"
            )
        }
        self.assertEqual(
            candidates["shahrosanaat_ad"].confidence,
            ChannelAdmin.Confidence.UNLIKELY,
        )
        self.assertEqual(
            candidates["unrelated_user"].confidence,
            ChannelAdmin.Confidence.SUSPECTED,
        )

    def test_context_words_without_admin_word_are_unlikely(self):
        candidates = {
            item.handle: item
            for item in extract_handles(
                "کانال رضایت @plain_user\nلینک @other_user", "chan"
            )
        }
        self.assertEqual(
            candidates["plain_user"].confidence,
            ChannelAdmin.Confidence.UNLIKELY,
        )
        self.assertEqual(
            candidates["other_user"].confidence,
            ChannelAdmin.Confidence.UNLIKELY,
        )

    def test_strong_word_prevents_unlikely(self):
        candidates = {
            item.handle: item
            for item in extract_handles(
                "کانال رضایت، پشتیبانی @plain_user", "chan"
            )
        }
        self.assertEqual(
            candidates["plain_user"].confidence,
            ChannelAdmin.Confidence.LIKELY,
        )

    def test_handle_hints_promote_to_likely(self):
        handles = [
            "admin_x",
            "adm_x",
            "modir_x",
            "support_x",
            "order_x",
            "poshtiban_x",
            "sefaresh_x",
        ]
        text = "\n".join(f"@ {handle}".replace("@ ", "@") for handle in handles)
        candidates = {
            item.handle: item for item in extract_handles(text, "chan")
        }
        for handle in handles:
            self.assertEqual(
                candidates[handle].confidence,
                ChannelAdmin.Confidence.LIKELY,
                handle,
            )

    def test_handle_hint_overrides_unlikely_context(self):
        candidates = {
            item.handle: item
            for item in extract_handles("کانال رضایت @support_x", "chan")
        }
        self.assertEqual(
            candidates["support_x"].confidence,
            ChannelAdmin.Confidence.LIKELY,
        )

    def test_context_admin_word_beats_own_channel_overlap(self):
        # These two handles contain the channel's own id, but the context line
        # explicitly says مدیر/ادمین, so the own-channel rule must not downgrade
        # them to ``unlikely``.
        candidates = {
            item.handle: item
            for item in extract_handles(
                "🆔مدیر آموزش: @M_namazsobhiha", "namazsobhiha"
            )
        }
        self.assertEqual(
            candidates["m_namazsobhiha"].confidence,
            ChannelAdmin.Confidence.LIKELY,
        )
        candidates = {
            item.handle: item
            for item in extract_handles(
                "ادمین : @Nazinehtansup", "nazinehtan"
            )
        }
        self.assertEqual(
            candidates["nazinehtansup"].confidence,
            ChannelAdmin.Confidence.LIKELY,
        )

    def test_sup_handle_hint_is_likely(self):
        candidates = {
            item.handle: item
            for item in extract_handles("@nazinehtansup", "other_channel")
        }
        self.assertEqual(
            candidates["nazinehtansup"].confidence,
            ChannelAdmin.Confidence.LIKELY,
        )

    def test_posts_are_always_suspected(self):
        candidates = {
            item.handle: item
            for item in extract_handles(
                "پشتیبانی @help_admin",
                "chan",
                ChannelAdmin.Source.POSTS,
            )
        }
        self.assertEqual(
            candidates["help_admin"].confidence,
            ChannelAdmin.Confidence.SUSPECTED,
        )
        candidates = {
            item.handle: item
            for item in extract_handles(
                "کانال رضایت @plain_user",
                "chan",
                ChannelAdmin.Source.POSTS,
            )
        }
        self.assertEqual(
            candidates["plain_user"].confidence,
            ChannelAdmin.Confidence.SUSPECTED,
        )


class BlocklistTests(TestCase):
    def test_extraction_marks_exact_and_contains_matches_rejected(self):
        AdminBlocklist.objects.create(
            pattern="spam_admin", match_type=AdminBlocklist.MatchType.EXACT
        )
        AdminBlocklist.objects.create(
            pattern="rezayat", match_type=AdminBlocklist.MatchType.CONTAINS
        )
        existing_admin = AdminHandle.objects.create(
            handle="spam_admin", status=AdminHandle.Status.CONFIRMED
        )
        other_channel = Channel.objects.create(channel_id="block_other")
        other_relation = ChannelAdmin.objects.create(
            admin=existing_admin,
            channel=other_channel,
            platform="telegram",
            source=ChannelAdmin.Source.BIO,
            confidence=ChannelAdmin.Confidence.LIKELY,
            status=ChannelAdmin.Status.CONFIRMED,
        )
        channel = Channel.objects.create(
            channel_id="block_extract",
            bio="@spam_admin\n@rezayat_shop\n@good_user",
        )
        report = extract_admins()
        self.assertGreaterEqual(report.blocked, 2)
        spam = ChannelAdmin.objects.get(
            channel=channel, admin__handle="spam_admin"
        )
        rezayat = ChannelAdmin.objects.get(
            channel=channel, admin__handle="rezayat_shop"
        )
        good = ChannelAdmin.objects.get(
            channel=channel, admin__handle="good_user"
        )
        self.assertEqual(spam.status, ChannelAdmin.Status.REJECTED)
        self.assertEqual(rezayat.status, ChannelAdmin.Status.REJECTED)
        self.assertEqual(good.status, ChannelAdmin.Status.SUSPECTED)
        other_relation.refresh_from_db()
        self.assertEqual(other_relation.status, ChannelAdmin.Status.REJECTED)
        self.assertEqual(
            AdminHandle.objects.get(handle="spam_admin").status,
            AdminHandle.Status.REJECTED,
        )

    def test_apply_blocklist_rejects_existing_admins(self):
        admin = AdminHandle.objects.create(handle="old_spam")
        channel = Channel.objects.create(channel_id="block_apply")
        ChannelAdmin.objects.create(
            admin=admin,
            channel=channel,
            platform="telegram",
            source=ChannelAdmin.Source.BIO,
            confidence=ChannelAdmin.Confidence.LIKELY,
            status=ChannelAdmin.Status.CONFIRMED,
        )
        AdminBlocklist.objects.create(
            pattern="old_spam", match_type=AdminBlocklist.MatchType.EXACT
        )
        response = self.client.post(reverse("admins:blocklist_apply"))
        self.assertEqual(response.status_code, 302)
        admin.refresh_from_db()
        relation = ChannelAdmin.objects.get(admin=admin)
        self.assertEqual(admin.status, AdminHandle.Status.REJECTED)
        self.assertEqual(relation.status, ChannelAdmin.Status.REJECTED)

    def test_blocklist_add_delete_and_duplicate(self):
        response = self.client.post(
            reverse("admins:blocklist_add"),
            {
                "pattern": "@Spam_User",
                "match_type": "exact",
                "description": "test",
            },
        )
        self.assertEqual(response.status_code, 302)
        entry = AdminBlocklist.objects.get()
        self.assertEqual(entry.pattern, "spam_user")
        self.assertEqual(entry.match_type, "exact")

        self.client.post(
            reverse("admins:blocklist_add"),
            {"pattern": "spam_user", "match_type": "exact"},
        )
        self.assertEqual(AdminBlocklist.objects.count(), 1)

        response = self.client.post(
            reverse("admins:blocklist_delete", args=[entry.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(AdminBlocklist.objects.exists())

    def test_blocklist_page_renders(self):
        AdminBlocklist.objects.create(
            pattern="spam", match_type=AdminBlocklist.MatchType.CONTAINS
        )
        response = self.client.get(reverse("admins:blocklist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "فهرست مسدود")
        self.assertContains(response, "spam")
        self.assertContains(response, "اعمال دوباره فهرست مسدود")


class AdminQualityViewTests(TestCase):
    def setUp(self):
        self.category_a = Category.objects.create(name="دسته الف")
        self.category_b = Category.objects.create(name="دسته ب")

    def channel(self, channel_id, is_shop=False, members=1000):
        return Channel.objects.create(
            channel_id=channel_id,
            name=channel_id,
            is_shop=is_shop,
            members=members,
        )

    def admin(self, handle, platform="telegram", status="suspected"):
        return AdminHandle.objects.create(
            handle=handle, platform=platform, status=status
        )

    def link(
        self,
        admin,
        channel,
        confidence=ChannelAdmin.Confidence.LIKELY,
        source=ChannelAdmin.Source.BIO,
        status=ChannelAdmin.Status.SUSPECTED,
    ):
        return ChannelAdmin.objects.create(
            admin=admin,
            channel=channel,
            platform=admin.platform,
            source=source,
            confidence=confidence,
            status=status,
            context="متن زمینه",
        )

    def category(self, channel, category, rank=1):
        return ChannelCategory.objects.create(
            channel=channel,
            category=category,
            score=6,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.AUTO,
            matched_keywords=[],
            rank=rank,
            level=ChannelCategory.Level.STRONG,
        )

    def test_unlikely_hidden_by_default_on_list_and_details(self):
        likely_admin = self.admin("likely_user")
        unlikely_admin = self.admin("unlikely_user")
        channel_one = self.channel("quality_one")
        channel_two = self.channel("quality_two")
        self.link(likely_admin, channel_one)
        self.link(
            unlikely_admin,
            channel_two,
            confidence=ChannelAdmin.Confidence.UNLIKELY,
        )

        response = self.client.get(reverse("admins:list"), {"min": "1"})
        self.assertContains(response, "likely_user")
        self.assertNotContains(response, "unlikely_user")

        response = self.client.get(
            reverse("admins:list"), {"min": "1", "show_unlikely": "1"}
        )
        self.assertContains(response, "unlikely_user")

        response = self.client.get(
            reverse("admins:detail", args=[unlikely_admin.pk])
        )
        self.assertContains(response, "این ادمین به هیچ کانالی متصل نیست.")
        response = self.client.get(
            reverse("admins:detail", args=[unlikely_admin.pk]),
            {"show_unlikely": "1"},
        )
        self.assertContains(response, "quality_two")

        response = self.client.get(
            reverse("channels:detail", args=[channel_two.channel_id])
        )
        self.assertNotContains(response, "unlikely_user")
        response = self.client.get(
            reverse("channels:detail", args=[channel_two.channel_id]),
            {"show_unlikely": "1"},
        )
        self.assertContains(response, "unlikely_user")

    def test_category_filters_force_min_two_channels(self):
        for params in (
            {"cat_min": "2"},
            {"cats": [self.category_a.pk, self.category_b.pk]},
            {"shop_both": "1"},
        ):
            filters = parse_filters(query(**params, min="0"))
            self.assertTrue(filters.category_filters_active)
            self.assertEqual(filters.min_channels, 2)

        admin = self.admin("single_channel")
        channel = self.channel("single_channel_one")
        self.link(admin, channel)
        self.category(channel, self.category_a, rank=1)
        result = filtered_admins(parse_filters(query(cat_min="2")))
        self.assertFalse(result.filter(pk=admin.pk).exists())

    def test_presets_and_default_sort(self):
        response = self.client.get(reverse("admins:list"))
        self.assertContains(response, "دسته اصلی متفاوت دارند")
        self.assertContains(response, "هم فروشگاهی و هم غیرفروشگاهی")
        self.assertContains(response, "ادمین‌های مشترک:")
        filters = parse_filters(query())
        self.assertEqual(filters.sort, "channel_count")
        self.assertEqual(filters.direction, "desc")
        self.assertEqual(filters.source, "bio")
        self.assertEqual(filters.min_channels, 1)

    def test_first_visit_lists_single_channel_admins_and_shared_count(self):
        single = self.admin("single_user")
        shared = self.admin("multi_user")
        self.link(single, self.channel("single_chan"))
        self.link(shared, self.channel("multi_chan_one"))
        self.link(shared, self.channel("multi_chan_two"))

        response = self.client.get(reverse("admins:list"))
        self.assertContains(response, "single_user")
        self.assertContains(response, "multi_user")
        self.assertEqual(response.context["shared_admin_count"], 1)
        self.assertContains(response, "admin-shared-count\">۱</strong>")

    def test_source_filter_defaults_to_bio_and_can_show_posts(self):
        bio_admin = self.admin("bio_user")
        post_admin = self.admin("post_user")
        channel_one = self.channel("source_one")
        channel_two = self.channel("source_two")
        self.link(bio_admin, channel_one, source=ChannelAdmin.Source.BIO)
        self.link(
            post_admin,
            channel_two,
            source=ChannelAdmin.Source.POSTS,
            confidence=ChannelAdmin.Confidence.SUSPECTED,
        )

        response = self.client.get(reverse("admins:list"), {"min": "1"})
        self.assertContains(response, "bio_user")
        self.assertNotContains(response, "post_user")

        response = self.client.get(
            reverse("admins:list"), {"min": "1", "source": "posts"}
        )
        self.assertContains(response, "post_user")
        self.assertNotContains(response, "bio_user")

        response = self.client.get(
            reverse("admins:list"), {"min": "1", "source": "all"}
        )
        self.assertContains(response, "post_user")
        self.assertContains(response, "bio_user")

    def test_shared_account_badge_and_threshold(self):
        admin = self.admin("shared_user")
        for index in range(3):
            self.link(admin, self.channel(f"shared_channel_{index}"))
        result = run_query(parse_filters(query(min="1", shared_n="2")))
        row = next(item for item in result.rows if item["handle"] == "shared_user")
        self.assertTrue(row["is_shared"])
        self.assertEqual(row["channel_count"], 3)

        response = self.client.get(
            reverse("admins:list"), {"min": "1", "shared_n": "2"}
        )
        self.assertContains(response, "حساب پرتکرار")
        self.assertContains(response, "ادمین‌های مشترک:")
        self.assertContains(response, "admin-shared-count")

        result = run_query(parse_filters(query(min="1", shared_n="5")))
        row = next(item for item in result.rows if item["handle"] == "shared_user")
        self.assertFalse(row["is_shared"])

    def test_main_categories_column_and_export(self):
        admin = self.admin("category_user")
        channel_one = self.channel("main_cat_one")
        channel_two = self.channel("main_cat_two")
        self.link(admin, channel_one)
        self.link(admin, channel_two)
        self.category(channel_one, self.category_a, rank=1)
        self.category(channel_two, self.category_b, rank=1)

        result = run_query(parse_filters(query(min="2")))
        row = next(item for item in result.rows if item["handle"] == "category_user")
        self.assertEqual(row["main_categories"], ["دسته الف", "دسته ب"])

        response = self.client.get(reverse("admins:export", args=["csv"]))
        body = b"".join(response.streaming_content).decode("utf-8-sig")
        self.assertIn("دسته‌های اصلی", body)
        self.assertIn("دسته الف", body)
        self.assertIn("دسته ب", body)

    def test_not_admin_rejects_all_and_adds_blocklist(self):
        admin = self.admin("not_admin_user")
        channel_one = self.channel("not_admin_one")
        channel_two = self.channel("not_admin_two")
        self.link(admin, channel_one, status=ChannelAdmin.Status.CONFIRMED)
        self.link(admin, channel_two, status=ChannelAdmin.Status.CONFIRMED)

        response = self.client.post(
            reverse("admins:not_admin", args=[admin.pk]),
            {"add_blocklist": "1"},
        )
        self.assertEqual(response.status_code, 302)
        admin.refresh_from_db()
        self.assertEqual(admin.status, AdminHandle.Status.REJECTED)
        self.assertEqual(
            ChannelAdmin.objects.filter(
                admin=admin, status=ChannelAdmin.Status.REJECTED
            ).count(),
            2,
        )
        self.assertTrue(
            AdminBlocklist.objects.filter(
                pattern="not_admin_user",
                match_type=AdminBlocklist.MatchType.EXACT,
            ).exists()
        )

    def test_rejected_admins_are_hidden_by_default(self):
        admin = self.admin("rejected_user", status="rejected")
        channel = self.channel("rejected_channel")
        self.link(
            admin,
            channel,
            status=ChannelAdmin.Status.REJECTED,
        )
        response = self.client.get(reverse("admins:list"), {"min": "1"})
        self.assertNotContains(response, "rejected_user")
        response = self.client.get(
            reverse("admins:list"), {"min": "1", "clean": "0"}
        )
        self.assertContains(response, "rejected_user")
