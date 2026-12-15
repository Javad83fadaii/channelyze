"""Stage 10 tests: admin extraction, filters, UI and exports."""

from __future__ import annotations

from io import BytesIO

from django.http import QueryDict
from django.test import TestCase, override_settings
from django.urls import reverse

from categories.models import Category, ChannelCategory
from channels.admin_extraction import (
    extract_admins,
    extract_handles,
    normalize_handle,
)
from channels.models import AdminHandle, Channel, ChannelAdmin, Post

from .filters import filtered_admins, parse_filters


def query(**params) -> QueryDict:
    qd = QueryDict(mutable=True)
    for key, value in params.items():
        if isinstance(value, (list, tuple)):
            qd.setlist(key, [str(item) for item in value])
        else:
            qd[key] = str(value)
    return qd


class ExtractionPatternTests(TestCase):
    def test_normalize_handle_rules(self):
        self.assertEqual(normalize_handle("@Some_Admin"), "some_admin")
        self.assertEqual(normalize_handle("some_admin."), "some_admin")
        self.assertIsNone(normalize_handle("abc"))
        self.assertIsNone(normalize_handle("1abc"))
        self.assertIsNone(normalize_handle("bad-handle"))
        self.assertIsNone(normalize_handle("a" * 33))

    def test_all_supported_patterns_and_platforms(self):
        text = "\n".join(
            [
                "@MainAdmin",
                "https://t.me/tele_admin",
                "telegram.me/second_admin",
                "eitaa.com/eitaa_admin",
                "ble.ir/bale_admin",
                "rubika.ir/rubika_admin",
                "instagram.com/insta_admin",
            ]
        )
        found = {
            (item.platform, item.handle)
            for item in extract_handles(text, "own_channel")
        }
        expected = {
            ("telegram", "mainadmin"),
            ("telegram", "tele_admin"),
            ("telegram", "second_admin"),
            ("eitaa", "eitaa_admin"),
            ("bale", "bale_admin"),
            ("rubika", "rubika_admin"),
            ("instagram", "insta_admin"),
        }
        self.assertEqual(found, expected)

    def test_email_invite_own_channel_and_bot_rules(self):
        text = "\n".join(
            [
                "ایمیل: name@example.com",
                "https://t.me/joinchat/abc123",
                "https://t.me/+invite",
                "https://t.me/c/12345",
                "@own_channel",
                "@supportbot",
                "@valid_admin",
            ]
        )
        handles = {item.handle for item in extract_handles(text, "own_channel")}
        self.assertIn("supportbot", handles)
        self.assertIn("valid_admin", handles)
        self.assertNotIn("example", handles)
        self.assertNotIn("abc123", handles)
        self.assertNotIn("invite", handles)
        self.assertNotIn("own_channel", handles)
        self.assertNotIn("12345", handles)

    def test_bot_is_marked_and_hidden_by_default(self):
        channel = Channel.objects.create(
            channel_id="bot_channel", bio="@supportbot"
        )
        extract_admins()
        bot = AdminHandle.objects.get(handle="supportbot")
        self.assertTrue(bot.is_bot)
        self.assertTrue(
            ChannelAdmin.objects.filter(admin=bot, channel=channel).exists()
        )
        result = filtered_admins(parse_filters(query()))
        self.assertFalse(result.filter(pk=bot.pk).exists())
        result = filtered_admins(parse_filters(query(clean="0", min="1")))
        self.assertTrue(result.filter(pk=bot.pk).exists())

    def test_confidence_and_context_follow_the_line(self):
        text = "\n".join(
            [
                "برای ثبت سفارش به @order_admin پیام دهید",
                "@plain_user",
            ]
        )
        candidates = {
            item.handle: item for item in extract_handles(text, "chan")
        }
        self.assertEqual(
            candidates["order_admin"].confidence,
            ChannelAdmin.Confidence.LIKELY,
        )
        self.assertEqual(
            candidates["plain_user"].confidence,
            ChannelAdmin.Confidence.SUSPECTED,
        )
        self.assertIn("ثبت سفارش", candidates["order_admin"].context)


class ExtractionDatabaseTests(TestCase):
    def test_extract_admins_saves_source_confidence_and_context(self):
        channel = Channel.objects.create(
            channel_id="extract_one",
            bio="پشتیبانی: @help_admin\nhttps://eitaa.com/eitaa_admin",
        )
        Post.objects.create(
            channel=channel,
            post_id="p1",
            kind=Post.Kind.LATEST,
            text="ارتباط با @post_admin",
        )
        report = extract_admins(scan_posts=True)
        self.assertEqual(report.channels_scanned, 1)
        self.assertEqual(report.posts_scanned, 1)
        help_relation = ChannelAdmin.objects.get(
            channel=channel, admin__handle="help_admin"
        )
        self.assertEqual(help_relation.source, ChannelAdmin.Source.BIO)
        self.assertEqual(
            help_relation.confidence, ChannelAdmin.Confidence.LIKELY
        )
        post_relation = ChannelAdmin.objects.get(
            channel=channel, admin__handle="post_admin"
        )
        self.assertEqual(post_relation.source, ChannelAdmin.Source.POSTS)

    def test_rerun_preserves_manual_statuses_and_rejected_handles(self):
        channel = Channel.objects.create(
            channel_id="idem",
            bio="مدیر: @first_admin\n@second_admin",
        )
        extract_admins()
        first = ChannelAdmin.objects.get(
            channel=channel, admin__handle="first_admin"
        )
        second = ChannelAdmin.objects.get(
            channel=channel, admin__handle="second_admin"
        )
        first.status = ChannelAdmin.Status.CONFIRMED
        first.save(update_fields=["status"])
        second.status = ChannelAdmin.Status.REJECTED
        second.save(update_fields=["status"])

        channel.bio = "مدیر: @first_admin\n@second_admin\n@third_admin"
        channel.save(update_fields=["bio"])
        extract_admins()

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, ChannelAdmin.Status.CONFIRMED)
        self.assertEqual(second.status, ChannelAdmin.Status.REJECTED)
        self.assertTrue(
            ChannelAdmin.objects.filter(
                channel=channel, admin__handle="third_admin"
            ).exists()
        )

    def test_globally_rejected_admin_is_not_readded(self):
        channel = Channel.objects.create(channel_id="rejected", bio="@old_admin")
        extract_admins()
        admin = AdminHandle.objects.get(handle="old_admin")
        admin.status = AdminHandle.Status.REJECTED
        admin.save(update_fields=["status"])
        ChannelAdmin.objects.filter(admin=admin).delete()
        extract_admins()
        self.assertFalse(ChannelAdmin.objects.filter(admin=admin).exists())

    def test_own_channel_id_is_not_saved(self):
        channel = Channel.objects.create(
            channel_id="my_own_channel", bio="@my_own_channel\n@other_admin"
        )
        extract_admins()
        self.assertFalse(
            ChannelAdmin.objects.filter(
                channel=channel, admin__handle="my_own_channel"
            ).exists()
        )
        self.assertTrue(
            ChannelAdmin.objects.filter(
                channel=channel, admin__handle="other_admin"
            ).exists()
        )


class AdminFilterTests(TestCase):
    def setUp(self):
        self.cat_a = Category.objects.create(name="دسته الف")
        self.cat_b = Category.objects.create(name="دسته ب")
        self.cat_c = Category.objects.create(name="دسته ج")

    def channel(self, channel_id, is_shop=False):
        return Channel.objects.create(
            channel_id=channel_id, name=channel_id, is_shop=is_shop
        )

    def admin(self, handle, platform="telegram", status="suspected", is_bot=False):
        return AdminHandle.objects.create(
            handle=handle,
            platform=platform,
            status=status,
            is_bot=is_bot,
        )

    def link(self, admin, channel, status="suspected"):
        return ChannelAdmin.objects.create(
            admin=admin,
            channel=channel,
            platform=admin.platform,
            source=ChannelAdmin.Source.BIO,
            confidence=ChannelAdmin.Confidence.LIKELY,
            status=status,
        )

    def category(self, channel, category, rank=1, level="strong"):
        return ChannelCategory.objects.create(
            channel=channel,
            category=category,
            score=6,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.AUTO,
            matched_keywords=[],
            rank=rank,
            level=level,
        )

    def test_minimum_channel_count_defaults_to_one(self):
        two = self.admin("two_channels")
        one = self.admin("one_channel")
        c1, c2, c3 = (
            self.channel("c1"),
            self.channel("c2"),
            self.channel("c3"),
        )
        self.link(two, c1)
        self.link(two, c2)
        self.link(one, c3)
        default = filtered_admins(parse_filters(query()))
        self.assertTrue(default.filter(pk=two.pk).exists())
        self.assertTrue(default.filter(pk=one.pk).exists())
        result = filtered_admins(parse_filters(query(min="2")))
        self.assertTrue(result.filter(pk=two.pk).exists())
        self.assertFalse(result.filter(pk=one.pk).exists())

    def test_category_count_bases(self):
        admin = self.admin("category_admin")
        c1, c2 = self.channel("cc1"), self.channel("cc2")
        self.link(admin, c1)
        self.link(admin, c2)
        self.category(c1, self.cat_a, rank=1, level="probable")
        self.category(c1, self.cat_b, rank=2, level="strong")
        self.category(c2, self.cat_a, rank=1, level="probable")
        self.category(c2, self.cat_c, rank=2, level="strong")

        main = filtered_admins(
            parse_filters(query(cat_min="2", cat_basis="main"))
        )
        self.assertFalse(main.filter(pk=admin.pk).exists())

        all_categories = filtered_admins(
            parse_filters(query(cat_min="2", cat_basis="all"))
        )
        self.assertTrue(all_categories.filter(pk=admin.pk).exists())

        strong = filtered_admins(
            parse_filters(
                query(cat_min="2", cat_basis="all", cat_strong="1")
            )
        )
        self.assertTrue(strong.filter(pk=admin.pk).exists())

        main_strong = filtered_admins(
            parse_filters(
                query(cat_min="1", cat_basis="main", cat_strong="1")
            )
        )
        self.assertFalse(main_strong.filter(pk=admin.pk).exists())

    def test_two_categories_are_required_together(self):
        both = self.admin("both_cats")
        only_a = self.admin("only_a")
        c1, c2, c3 = (
            self.channel("and1"),
            self.channel("and2"),
            self.channel("and3"),
        )
        self.link(both, c1)
        self.link(both, c2)
        self.link(only_a, c3)
        self.category(c1, self.cat_a, rank=1)
        self.category(c2, self.cat_b, rank=1)
        self.category(c3, self.cat_a, rank=1)

        result = filtered_admins(
            parse_filters(query(cats=[self.cat_a.pk, self.cat_b.pk]))
        )
        self.assertTrue(result.filter(pk=both.pk).exists())
        self.assertFalse(result.filter(pk=only_a.pk).exists())

    def test_shop_and_non_shop_channels_together(self):
        mixed = self.admin("mixed_shop")
        shops = self.admin("all_shops")
        c1, c2, c3, c4 = (
            self.channel("shop1", is_shop=True),
            self.channel("shop2", is_shop=False),
            self.channel("shop3", is_shop=True),
            self.channel("shop4", is_shop=True),
        )
        self.link(mixed, c1)
        self.link(mixed, c2)
        self.link(shops, c3)
        self.link(shops, c4)

        result = filtered_admins(parse_filters(query(shop_both="1")))
        self.assertTrue(result.filter(pk=mixed.pk).exists())
        self.assertFalse(result.filter(pk=shops.pk).exists())

    def test_clean_status_platform_and_search(self):
        confirmed = self.admin("confirmed_admin", status="confirmed")
        rejected = self.admin("rejected_admin", status="rejected")
        bot = self.admin("robot_admin", is_bot=True)
        eitaa = self.admin("eitaa_admin", platform="eitaa")
        channels = [self.channel(f"clean{i}") for i in range(8)]
        for admin, pair in (
            (confirmed, channels[0:2]),
            (rejected, channels[2:4]),
            (bot, channels[4:6]),
            (eitaa, channels[6:8]),
        ):
            for channel in pair:
                self.link(admin, channel)

        default = filtered_admins(parse_filters(query()))
        self.assertTrue(default.filter(pk=confirmed.pk).exists())
        self.assertFalse(default.filter(pk=rejected.pk).exists())
        self.assertFalse(default.filter(pk=bot.pk).exists())

        with_clean_off = filtered_admins(parse_filters(query(clean="0")))
        self.assertTrue(with_clean_off.filter(pk=rejected.pk).exists())
        self.assertTrue(with_clean_off.filter(pk=bot.pk).exists())

        by_platform = filtered_admins(parse_filters(query(platform="eitaa")))
        self.assertTrue(by_platform.filter(pk=eitaa.pk).exists())
        self.assertFalse(by_platform.filter(pk=confirmed.pk).exists())

        by_search = filtered_admins(parse_filters(query(q="confirmed")))
        self.assertTrue(by_search.filter(pk=confirmed.pk).exists())
        self.assertFalse(by_search.filter(pk=eitaa.pk).exists())

        by_status = filtered_admins(parse_filters(query(status=["confirmed"])))
        self.assertTrue(by_status.filter(pk=confirmed.pk).exists())
        self.assertFalse(by_status.filter(pk=eitaa.pk).exists())


class AdminViewTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="آموزشی")
        self.channels = [
            Channel.objects.create(
                channel_id=f"view{i}",
                name=f"کانال {i}",
                members=1000 + i,
                view_percent=20.0 + i,
                is_shop=i % 2 == 0,
            )
            for i in range(1, 3)
        ]
        for channel in self.channels:
            ChannelCategory.objects.create(
                channel=channel,
                category=self.category,
                score=6,
                source=ChannelCategory.Source.NAME,
                source_type=ChannelCategory.SourceType.AUTO,
                matched_keywords=["آموزش"],
                rank=1,
                level=ChannelCategory.Level.STRONG,
            )
        self.admin = AdminHandle.objects.create(handle="shared_admin")
        for channel in self.channels:
            ChannelAdmin.objects.create(
                admin=self.admin,
                channel=channel,
                platform="telegram",
                source=ChannelAdmin.Source.BIO,
                confidence=ChannelAdmin.Confidence.LIKELY,
                status=ChannelAdmin.Status.SUSPECTED,
                context="پشتیبانی: @shared_admin",
            )

    def test_admin_list_and_detail_render(self):
        response = self.client.get(reverse("admins:list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "shared_admin")
        self.assertContains(response, "admin-extract-form")
        self.assertContains(response, "خروجی Excel")
        # The admin filters use the same multi-select + "only this" pattern.
        self.assertContains(response, "data-multi-group")
        self.assertContains(response, "data-only-this")
        self.assertContains(response, 'name="cats"')
        self.assertNotContains(response, '<select name="cats" multiple')

        detail = self.client.get(reverse("admins:detail", args=[self.admin.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "view1")
        self.assertContains(detail, "آموزشی")
        self.assertContains(detail, "تأیید برای همه کانال‌ها")

    def test_admin_and_channel_status_actions(self):
        response = self.client.post(
            reverse("admins:status", args=[self.admin.pk]),
            {"status": "confirmed"},
        )
        self.assertEqual(response.status_code, 302)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.status, AdminHandle.Status.CONFIRMED)
        self.assertEqual(
            ChannelAdmin.objects.filter(
                admin=self.admin, status=ChannelAdmin.Status.CONFIRMED
            ).count(),
            2,
        )

        relation = ChannelAdmin.objects.filter(admin=self.admin).first()
        response = self.client.post(
            reverse(
                "admins:channel_status",
                args=[self.admin.pk, relation.channel.channel_id],
            ),
            {"status": "rejected"},
        )
        self.assertEqual(response.status_code, 302)
        relation.refresh_from_db()
        self.assertEqual(relation.status, ChannelAdmin.Status.REJECTED)

    def test_channel_detail_admin_section_and_manual_add(self):
        channel = self.channels[0]
        response = self.client.get(
            reverse("channels:detail", args=[channel.channel_id])
        )
        self.assertContains(response, "ادمین‌های استخراج‌شده")
        self.assertContains(response, "shared_admin")
        self.assertContains(response, "admin-manual-add")

        response = self.client.post(
            reverse("channels:admin_add", args=[channel.channel_id]),
            {"handle": "@Manual_Admin", "platform": "telegram"},
        )
        self.assertEqual(response.status_code, 302)
        relation = ChannelAdmin.objects.get(
            channel=channel, admin__handle="manual_admin"
        )
        self.assertEqual(relation.status, ChannelAdmin.Status.CONFIRMED)

        response = self.client.post(
            reverse(
                "channels:admin_status",
                args=[channel.channel_id, relation.pk],
            ),
            {"status": "rejected"},
        )
        self.assertEqual(response.status_code, 302)
        relation.refresh_from_db()
        self.assertEqual(relation.status, ChannelAdmin.Status.REJECTED)

    def test_channel_list_shared_admin_and_handle_search(self):
        other = Channel.objects.create(channel_id="other_channel")
        response = self.client.get(
            reverse("channels:list"), {"shared_admin": "1"}
        )
        self.assertContains(response, self.channels[0].channel_id)
        self.assertContains(response, self.channels[1].channel_id)
        self.assertNotContains(response, other.channel_id)

        response = self.client.get(
            reverse("channels:list"), {"admin": "shared_admin"}
        )
        self.assertContains(response, self.channels[0].channel_id)
        self.assertNotContains(response, other.channel_id)

    def test_exports_include_handle_categories_and_channel_ids(self):
        response = self.client.get(reverse("admins:export", args=["csv"]))
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])
        body = b"".join(response.streaming_content).decode("utf-8-sig")
        self.assertIn("shared_admin", body)
        self.assertIn("آموزشی", body)
        self.assertIn("view1", body)
        self.assertIn("view2", body)

        response = self.client.get(reverse("admins:export", args=["xlsx"]))
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])
        from openpyxl import load_workbook

        content = b"".join(response.streaming_content)
        workbook = load_workbook(BytesIO(content), read_only=True)
        sheet = workbook.active
        values = [str(cell.value) for cell in next(sheet.iter_rows())]
        self.assertIn("آیدی", values)
        self.assertIn("شناسه کانال‌ها", values)

    @override_settings(ADMIN_EXTRACTION_SYNC_JOBS=True)
    def test_extraction_job_endpoint(self):
        response = self.client.post(reverse("admins:extract_start"))
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        status = self.client.get(payload["status_url"])
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["job"]["status"], "done")
