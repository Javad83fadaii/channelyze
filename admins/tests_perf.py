"""Stage 10 performance test: extract admins from 90,000 synthetic bios."""

from __future__ import annotations

import time

from django.test import TestCase

from channels.admin_extraction import extract_admins
from channels.models import AdminHandle, Channel, ChannelAdmin

CHANNEL_COUNT = 90_000
UNIQUE_ADMINS = 2_000


class AdminExtractionPerformanceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        pending = []
        for index in range(CHANNEL_COUNT):
            handle = f"admin_{index % UNIQUE_ADMINS:04d}"
            bio = f"پشتیبانی و ثبت سفارش: @{handle}"
            pending.append(
                Channel(
                    channel_id=f"adminperf{index:06d}",
                    name=f"کانال {index}",
                    bio=bio,
                )
            )
            if len(pending) >= 5000:
                Channel.objects.bulk_create(pending, batch_size=5000)
                pending = []
        if pending:
            Channel.objects.bulk_create(pending, batch_size=5000)
        cls.setup_seconds = 0.0

    def test_extraction_of_90k_bios(self):
        started = time.perf_counter()
        report = extract_admins()
        elapsed = time.perf_counter() - started
        print(
            f"PERF admin extraction 90k bios: {elapsed:.2f}s "
            f"(admins={AdminHandle.objects.count()}, "
            f"relations={ChannelAdmin.objects.count()})"
        )
        self.assertEqual(report.channels_scanned, CHANNEL_COUNT)
        self.assertGreaterEqual(AdminHandle.objects.count(), UNIQUE_ADMINS)
        self.assertGreaterEqual(ChannelAdmin.objects.count(), CHANNEL_COUNT)
        self.assertLess(elapsed, 30, f"extraction took {elapsed:.2f}s")
