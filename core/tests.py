"""Tests for Persian text normalization and tokenization.

The example strings are real values taken from ``data_input/sample_200.csv``
(channel names, bios and post texts), so the tests protect the exact cases the
importer will meet.
"""

import time

from django.test import SimpleTestCase

from .text import normalize_fa, tokenize

# Real sample values (channel names).
NAME_ARABIC_YEH_KAF = "فروش سکه کافه ايتا و ممبرزگرام "
NAME_ZWNJ = "عکاسِ‌خونه رترو"
NAME_ZWNJ_LONG = "صندوق قرض‌الحسنه خانگی یاران امام زمان عج 💫🌺"

# Real sample value (bio).
BIO_HANDLE = "ارتباط با مدیر @admin6886\nتویسرکان نیوز، رسانه‌ایی برای همه مردم ایران 🇮🇷"
BIO_DIACRITICS = "إِلَهِي وَ رَبِّي مَنْ لِي غَيْرُكَ❤️‍🩹\n\nدر دالان خیال، قدم می‌زنم ..."

# Real sample value (post text).
POST_DIGITS_EMOJI = "🛒🛒⭕️شماره تماس: ۰۹۱۳۰۱۰۳۷۶۷☎️\n\n🚚🚛ارسال به سراسر کشور"
POST_ALEF = "این تونل اوراسیای استانبوله؛ تونی که اروپا و آسیا رو از زیر دریا"


class LetterNormalizationTests(SimpleTestCase):
    def test_arabic_yeh_and_kaf(self):
        self.assertEqual(
            normalize_fa(NAME_ARABIC_YEH_KAF),
            "فروش سکه کافه ایتا و ممبرزگرام",
        )

    def test_other_arabic_letters(self):
        self.assertEqual(normalize_fa("ۀ"), "ه")
        self.assertEqual(normalize_fa("ة"), "ه")
        for variant in ("أ", "إ", "ٱ"):
            self.assertEqual(normalize_fa(variant), "ا")
        self.assertEqual(normalize_fa("ؤ"), "و")
        self.assertEqual(normalize_fa("ئ"), "ی")

    def test_alef_madda(self):
        self.assertEqual(normalize_fa("آموزش"), "اموزش")
        self.assertEqual(
            normalize_fa(POST_ALEF),
            "این تونل اوراسیای استانبوله تونی که اروپا و اسیا رو از زیر دریا",
        )

    def test_diacritics_are_removed_without_adding_spaces(self):
        self.assertEqual(normalize_fa("مُحَمَّد"), "محمد")
        self.assertEqual(
            normalize_fa(BIO_DIACRITICS),
            "الهی و ربی من لی غیرک در دالان خیال قدم می زنم",
        )

    def test_tatweel_is_removed(self):
        self.assertEqual(normalize_fa("خـــوب"), "خوب")
        self.assertEqual(normalize_fa("خـــوب مُحَمَّد ۱۲۳٤٥٦"), "خوب محمد 123456")


class ZwnjPolicyTests(SimpleTestCase):
    """ZWNJ becomes a normal space (decision documented in ``core.text``)."""

    def test_zwnj_becomes_a_space_between_words(self):
        self.assertEqual(normalize_fa(NAME_ZWNJ), "عکاس خونه رترو")
        self.assertEqual(normalize_fa("می‌خواهم"), "می خواهم")
        self.assertEqual(normalize_fa("آموزش‌آنلاین"), "اموزش انلاین")

    def test_spaced_and_zwnj_spellings_produce_the_same_tokens(self):
        self.assertEqual(tokenize("می‌خواهم"), tokenize("می خواهم"))
        self.assertEqual(tokenize("می‌خواهم"), ["می", "خواهم"])

    def test_zwnj_in_a_real_name(self):
        self.assertEqual(
            normalize_fa(NAME_ZWNJ_LONG),
            "صندوق قرض الحسنه خانگی یاران امام زمان عج",
        )

    def test_text_typed_without_zwnj_stays_joined(self):
        # Accepted trade-off: nothing can restore a missing ZWNJ.
        self.assertEqual(normalize_fa("میخواهم"), "میخواهم")
        self.assertEqual(tokenize("میخواهم"), ["میخواهم"])


class InvisibleCharacterTests(SimpleTestCase):
    def test_zwj_and_bidi_controls_are_removed(self):
        self.assertEqual(normalize_fa("سلا\u200dم"), "سلام")
        for char in ("\u200e", "\u200f", "\u202a", "\u202e", "\u2060", "\ufeff", "\u00ad"):
            self.assertEqual(normalize_fa(f"سلام{char}دنیا"), "سلامدنیا")

    def test_zero_width_and_no_break_spaces_become_spaces(self):
        self.assertEqual(normalize_fa("سلام\u200bدنیا"), "سلام دنیا")
        self.assertEqual(normalize_fa("سلام\u00a0دنیا"), "سلام دنیا")
        self.assertEqual(normalize_fa("سلام\u202fدنیا"), "سلام دنیا")


class DigitAndLatinTests(SimpleTestCase):
    def test_persian_and_arabic_digits(self):
        self.assertEqual(normalize_fa("۰۱۲۳۴۵۶۷۸۹"), "0123456789")
        self.assertEqual(normalize_fa("٠١٢٣٤٥٦٧٨٩"), "0123456789")
        self.assertEqual(
            normalize_fa(POST_DIGITS_EMOJI),
            "شماره تماس 09130103767 ارسال به سراسر کشور",
        )

    def test_latin_is_lowercased_and_underscore_is_kept(self):
        self.assertEqual(
            normalize_fa("ICT TEST_2024 @hoodiland_vitrin"),
            "ict test_2024 hoodiland_vitrin",
        )
        self.assertEqual(normalize_fa("https://eitaa.com/Heyati_News"), "https eitaa com heyati_news")

    def test_underscore_touching_persian_becomes_a_space(self):
        self.assertEqual(normalize_fa("#تشک_مهمان"), "تشک مهمان")
        self.assertEqual(normalize_fa("_بیرونی_خانگی_لباس"), "بیرونی خانگی لباس")
        self.assertEqual(normalize_fa("سلام_دنیا"), "سلام دنیا")

    def test_underscore_between_latin_and_digits_is_kept(self):
        for token in ("modares_abdollahi", "banoo_9571", "test_2024", "a_b"):
            self.assertEqual(normalize_fa(token), token)
        self.assertEqual(normalize_fa("آیدی @hoodiland_vitrin"), "ایدی hoodiland_vitrin")

    def test_underscore_next_to_persian_and_digits(self):
        self.assertEqual(normalize_fa("پوشاک_2024"), "پوشاک 2024")
        self.assertEqual(normalize_fa("2024_پوشاک"), "2024 پوشاک")


class CleanupTests(SimpleTestCase):
    def test_emoji_and_punctuation_become_spaces(self):
        self.assertEqual(normalize_fa("🔥🔥 تخفیف!!! ۵۰٪ 🎉"), "تخفیف 50")
        self.assertEqual(normalize_fa(BIO_HANDLE),
                         "ارتباط با مدیر admin6886 تویسرکان نیوز رسانه ایی برای همه مردم ایران")

    def test_none_and_empty_input(self):
        for value in (None, "", "   ", "!!!***", "\u200c\u200b"):
            self.assertEqual(normalize_fa(value), "")
            self.assertEqual(tokenize(value), [])

    def test_non_string_input_does_not_crash(self):
        self.assertEqual(normalize_fa(123), "123")
        self.assertEqual(normalize_fa(4.5), "4 5")
        self.assertIsInstance(normalize_fa(object()), str)

    def test_whitespace_is_collapsed_and_stripped(self):
        self.assertEqual(normalize_fa("  سلام \n\n دنیا\t!"), "سلام دنیا")

    def test_result_is_idempotent(self):
        samples = [
            NAME_ARABIC_YEH_KAF,
            NAME_ZWNJ,
            NAME_ZWNJ_LONG,
            BIO_HANDLE,
            BIO_DIACRITICS,
            POST_DIGITS_EMOJI,
            POST_ALEF,
        ]
        for sample in samples:
            once = normalize_fa(sample)
            self.assertEqual(normalize_fa(once), once)


class TokenizeTests(SimpleTestCase):
    def test_tokenize_real_post(self):
        self.assertEqual(
            tokenize("این تونل اوراسیای استانبوله؛ تونی که اروپا و آسیا رو از زیر دریا"),
            ["این", "تونل", "اوراسیای", "استانبوله", "تونی", "که", "اروپا", "و", "اسیا", "رو", "از", "زیر", "دریا"],
        )

    def test_tokenize_keeps_underscore_tokens(self):
        self.assertEqual(tokenize("آیدی @hoodiland_vitrin"), ["ایدی", "hoodiland_vitrin"])

    def test_tokenize_splits_persian_underscores(self):
        self.assertEqual(tokenize("#تشک_مهمان"), ["تشک", "مهمان"])

    def test_tokenize_matches_normalized_output(self):
        for sample in (BIO_HANDLE, POST_DIGITS_EMOJI, NAME_ZWNJ):
            self.assertEqual(tokenize(sample), normalize_fa(sample).split())


class PerformanceTests(SimpleTestCase):
    """Guards the bulk-import target: ~120k texts in a few seconds."""

    # Real texts average ~250 characters, so five snippets are joined together.
    # The limit is generous because the test suite may share a busy machine;
    # an idle laptop normalizes this batch in about 5-6 seconds.
    LIMIT_SECONDS = 30.0

    def test_120k_texts_are_normalized_quickly(self):
        seeds = [
            NAME_ARABIC_YEH_KAF,
            NAME_ZWNJ,
            NAME_ZWNJ_LONG,
            BIO_HANDLE,
            BIO_DIACRITICS,
            POST_DIGITS_EMOJI,
            POST_ALEF,
        ]
        templates = [
            " ".join(seeds[(offset + step) % len(seeds)] for step in range(5))
            for offset in range(len(seeds))
        ]
        texts = [templates[index % len(templates)] for index in range(120_000)]
        self.assertGreater(sum(map(len, texts)), 20_000_000)

        start = time.perf_counter()
        results = [normalize_fa(text) for text in texts]
        elapsed = time.perf_counter() - start

        self.assertEqual(len(results), 120_000)
        self.assertTrue(all(isinstance(item, str) for item in results[:100]))
        self.assertLess(elapsed, self.LIMIT_SECONDS, f"normalizing 120k texts took {elapsed:.2f}s")
