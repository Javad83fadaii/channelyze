"""Stage 6 performance test on 90,000 synthetic channels and 500,000 posts.

The data only exists inside the Django test database. Each filter scenario is
executed once and its real wall time is printed and asserted against a generous
cap; the report in the README uses the printed numbers.
"""

from __future__ import annotations

import time

from django.db import connection
from django.test import TestCase

from categories.models import Category, ChannelCategory
from core.text import normalize_fa

from .filters import parse_filters, run_query
from .fts import create_fts_schema, drop_fts_schema, fts5_supported
from .models import Channel, Post

CHANNEL_COUNT = 90_000
POST_COUNT = 500_000
LINK_COUNT = 120_000


class Stage6PerformanceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        started = time.perf_counter()
        cls.categories = [
            Category.objects.create(
                name=f"دسته تست {index}",
                color="#2f6fed",
                is_commercial=index < 4,
            )
            for index in range(12)
        ]
        cls._create_channels()
        cls._create_links()
        if fts5_supported(connection):
            drop_fts_schema(connection)
        cls._create_posts()
        cls._rebuild_fts()
        cls.setup_seconds = time.perf_counter() - started

    @classmethod
    def _create_channels(cls):
        pending = []
        statuses = [
            Channel.Status.COMPLETE,
            Channel.Status.LOW_ACTIVITY,
            Channel.Status.NO_DATA,
            Channel.Status.NOT_FOUND,
        ]
        for index in range(CHANNEL_COUNT):
            name = (
                "کانال آموزش فروشگاه نمونه"
                if index % 100 == 0
                else f"کانال شماره {index}"
            )
            bio = (
                "بیوی آموزشی و فروشگاهی"
                if index % 200 == 0
                else f"توضیح کوتاه کانال {index}"
            )
            pending.append(
                Channel(
                    channel_id=f"perf{index:06d}",
                    name=name,
                    name_norm=normalize_fa(name),
                    bio=bio,
                    bio_norm=normalize_fa(bio),
                    members=(index * 37) % 100_000,
                    view_percent=(
                        None if index % 10 == 0 else (index % 250) + 0.5
                    ),
                    avg_views_old=(
                        None if index % 10 == 0 else (index % 250) / 100
                    ),
                    status=statuses[index % len(statuses)],
                    is_shop=index % 7 == 0,
                )
            )
            if len(pending) >= 5000:
                Channel.objects.bulk_create(pending, batch_size=5000)
                pending = []
        if pending:
            Channel.objects.bulk_create(pending, batch_size=5000)

    @classmethod
    def _create_links(cls):
        channel_ids = list(
            Channel.objects.order_by("id").values_list("id", flat=True)
        )
        cls.channel_ids = channel_ids
        # 80,000 channels get a link, 40,000 of them get a second one, and
        # 10,000 stay uncategorized.
        target_ids = channel_ids[:80_000]
        pending = []
        for index in range(LINK_COUNT):
            position = index % len(target_ids)
            channel_id = target_ids[position]
            round_number = index // len(target_ids)
            category = cls.categories[
                (position % len(cls.categories) + round_number)
                % len(cls.categories)
            ]
            rank = 1 if round_number == 0 else 2
            pending.append(
                ChannelCategory(
                    channel_id=channel_id,
                    category=category,
                    score=8 if rank == 1 else 5,
                    source=ChannelCategory.Source.NAME,
                    source_type=ChannelCategory.SourceType.AUTO,
                    matched_keywords=[],
                    rank=rank,
                    level=(
                        ChannelCategory.Level.STRONG
                        if rank == 1
                        else ChannelCategory.Level.PROBABLE
                    ),
                    is_excluded=False,
                )
            )
            if len(pending) >= 5000:
                ChannelCategory.objects.bulk_create(
                    pending, batch_size=5000, ignore_conflicts=True
                )
                pending = []
        if pending:
            ChannelCategory.objects.bulk_create(
                pending, batch_size=5000, ignore_conflicts=True
            )

    @classmethod
    def _create_posts(cls):
        pending = []
        for index in range(POST_COUNT):
            channel_id = cls.channel_ids[index % len(cls.channel_ids)]
            text = (
                "آموزش خیاطی و فروش لباس"
                if index % 1000 == 0
                else f"متن معمولی پست {index}"
            )
            pending.append(
                Post(
                    channel_id=channel_id,
                    post_id=str(index),
                    text=text,
                    text_norm=normalize_fa(text),
                    views=index % 10_000,
                    kind=(
                        Post.Kind.LATEST
                        if index % 2 == 0
                        else Post.Kind.OLDER
                    ),
                )
            )
            if len(pending) >= 5000:
                Post.objects.bulk_create(pending, batch_size=5000)
                pending = []
        if pending:
            Post.objects.bulk_create(pending, batch_size=5000)

    @classmethod
    def _rebuild_fts(cls):
        if not fts5_supported(connection):
            cls.fts_ready = False
            return
        drop_fts_schema(connection)
        create_fts_schema(connection)
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO channels_post_fts(channels_post_fts) VALUES('rebuild')"
            )
        cls.fts_ready = True

    def _time(self, label, params):
        params.setdefault("per_page", "50")
        started = time.perf_counter()
        result = run_query(parse_filters(params))
        elapsed = (time.perf_counter() - started) * 1000
        print(
            f"PERF {label}: {elapsed:.1f} ms (total={result.total}, "
            f"rows={len(result.rows)})"
        )
        self.assertLess(elapsed, 2500, f"{label} took {elapsed:.1f} ms")
        return elapsed

    def test_filter_timings(self):
        cat_a = self.categories[0].pk
        cat_b = self.categories[1].pk
        scenarios = [
            ("بدون فیلتر", {}),
            ("درصد بازدید", {"vmin": "50", "vmax": "200"}),
            ("NULL فقط", {"vnull": "only"}),
            ("اعضا", {"mmin": "1000", "mmax": "50000"}),
            (
                "وضعیت",
                {"status": ["complete", "low_activity"]},
            ),
            (
                "دسته AND",
                {"cats": [cat_a, cat_b], "cat_logic": "and"},
            ),
            (
                "دسته OR",
                {"cats": [cat_a, cat_b], "cat_logic": "or"},
            ),
            (
                "دسته exclude",
                {"cats": [cat_a, cat_b], "cat_logic": "exclude"},
            ),
            (
                "فقط دسته اصلی",
                {"cats": [cat_a], "cat_main": "1"},
            ),
            ("سطح قوی", {"level": "strong"}),
            ("حداقل دو دسته", {"cat_min": "2"}),
            ("بدون دسته", {"uncategorized": "1"}),
            ("فروشنده", {"shop": "yes"}),
            (
                "جستجوی نام",
                {"q": "آموزش", "scope": ["name"], "mode": "all"},
            ),
            (
                "جستجوی بیو",
                {"q": "فروشگاهی", "scope": ["bio"], "mode": "all"},
            ),
            (
                "جستجوی پست (FTS)",
                {"q": "آموزش", "scope": ["posts"], "mode": "phrase"},
            ),
            (
                "جستجوی ترکیبی",
                {
                    "q": "آموزش فروش",
                    "scope": ["name", "bio", "posts"],
                    "mode": "any",
                },
            ),
            (
                "ترکیب سنگین",
                {
                    "vmin": "20",
                    "vnull": "exclude",
                    "mmin": "500",
                    "status": ["complete", "low_activity"],
                    "cats": [cat_a],
                    "cat_logic": "or",
                    "level": "strong",
                    "cat_min": "1",
                    "shop": "all",
                    "sort": "view_percent",
                    "dir": "desc",
                },
            ),
            (
                "صفحه عمیق",
                {"sort": "members", "dir": "desc", "page": "1000"},
            ),
        ]
        self.assertGreater(len(self.channel_ids), 80_000)
        for label, params in scenarios:
            self._time(label, params)

    def test_fts_rebuilt_for_performance_data(self):
        if not self.fts_ready:
            self.skipTest("FTS5 در این نسخه SQLite موجود نیست")
        result = run_query(
            parse_filters(
                {"q": "آموزش", "scope": ["posts"], "mode": "phrase"}
            )
        )
        self.assertGreater(result.total, 0)

    def test_fts_trigram_substring_speed_under_200ms(self):
        """A mid-word substring must match and stay fast on 500k posts."""
        if not self.fts_ready:
            self.skipTest("FTS5 در این نسخه SQLite موجود نیست")
        started = time.perf_counter()
        result = run_query(
            parse_filters(
                {"q": "یاط", "scope": ["posts"], "mode": "all", "per_page": "50"}
            )
        )
        elapsed = (time.perf_counter() - started) * 1000
        self.assertGreater(result.total, 0)
        self.assertLess(elapsed, 200, f"trigram search took {elapsed:.1f} ms")
