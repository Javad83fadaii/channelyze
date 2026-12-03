"""Forms for the category and keyword management pages."""

from __future__ import annotations

import re

from django import forms

from core.text import normalize_fa

from .models import (
    CategorizationSettings,
    Category,
    Keyword,
)
from .scoring import (
    STRENGTH_LABELS,
    STRENGTH_SCORES,
    scores_for_strength,
    strength_for_scores,
)

_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name", "color", "is_commercial", "is_active"]
        widgets = {
            "color": forms.TextInput(attrs={"type": "color"}),
        }

    def clean_name(self):
        name = (self.cleaned_data["name"] or "").strip()
        if not name:
            raise forms.ValidationError("نام دسته خالی است.")
        return name

    def clean_color(self):
        color = (self.cleaned_data["color"] or "").strip()
        if not _HEX_COLOR.match(color):
            raise forms.ValidationError("رنگ باید به شکل #RRGGBB باشد.")
        return color


class KeywordForm(forms.ModelForm):
    strength = forms.ChoiceField(
        label="نوع کلیدواژه",
        choices=[(key, label) for key, label in STRENGTH_LABELS.items()],
        required=False,
        help_text="با انتخاب نوع، سه امتیاز زیر پر می‌شوند و بعد قابل ویرایش‌اند.",
    )
    score_name = forms.FloatField(
        label="امتیاز نام",
        required=False,
        initial=6,
        widget=forms.NumberInput(attrs={"step": "any"}),
    )
    score_bio = forms.FloatField(
        label="امتیاز بیو",
        required=False,
        initial=4,
        widget=forms.NumberInput(attrs={"step": "any"}),
    )
    score_posts = forms.FloatField(
        label="امتیاز هر پست",
        required=False,
        initial=2,
        widget=forms.NumberInput(attrs={"step": "any"}),
    )

    class Meta:
        model = Keyword
        fields = [
            "category",
            "phrase",
            "match_mode",
            "score_name",
            "score_bio",
            "score_posts",
            "is_active",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.is_bound:
            return
        if self.instance.pk:
            self.fields["strength"].initial = strength_for_scores(
                self.instance.score_name,
                self.instance.score_bio,
                self.instance.score_posts,
            )
        else:
            self.fields["strength"].initial = "strong"
            for field_name, value in zip(
                ("score_name", "score_bio", "score_posts"),
                STRENGTH_SCORES["strong"],
            ):
                self.fields[field_name].initial = value

    def clean_phrase(self):
        phrase = (self.cleaned_data["phrase"] or "").strip()
        if not phrase:
            raise forms.ValidationError("عبارت کلیدواژه خالی است.")
        return phrase

    def clean(self):
        cleaned = super().clean()
        category = cleaned.get("category")
        phrase = cleaned.get("phrase")
        strength = cleaned.get("strength") or "strong"
        defaults = scores_for_strength(strength)
        for field_name, default in zip(
            ("score_name", "score_bio", "score_posts"), defaults
        ):
            if cleaned.get(field_name) is None:
                cleaned[field_name] = default

        if category and phrase:
            duplicate = Keyword.objects.filter(
                category=category, phrase_norm=normalize_fa(phrase)
            )
            if self.instance.pk:
                duplicate = duplicate.exclude(pk=self.instance.pk)
            if duplicate.exists():
                self.add_error("phrase", "این کلیدواژه در همین دسته وجود دارد.")
        return cleaned

    def save(self, commit=True):
        keyword = super().save(commit=False)
        # Keep the deprecated weight column roughly in sync for older data
        # exports and admin screens; the engine reads the score fields.
        keyword.weight = int(round((keyword.score_name or 0) / 3))
        if commit:
            keyword.save()
            self.save_m2m()
        return keyword


class CategorizationSettingsForm(forms.ModelForm):
    class Meta:
        model = CategorizationSettings
        fields = [
            "min_score",
            "posts_cap",
            "posts_only_min_score",
            "strong_score",
            "relative_cutoff",
            "max_categories",
            "post_limit",
        ]

    def clean_relative_cutoff(self):
        value = self.cleaned_data["relative_cutoff"]
        if value is not None and not 0 <= value <= 100:
            raise forms.ValidationError("درصد باید بین ۰ تا ۱۰۰ باشد.")
        return value

    def clean_max_categories(self):
        value = self.cleaned_data["max_categories"]
        if value is not None and value < 0:
            raise forms.ValidationError("تعداد دسته نمی‌تواند منفی باشد.")
        return value

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("min_score") is None:
            self.add_error("min_score", "حداقل امتیاز لازم است.")
        return cleaned


class ExclusionForm(forms.Form):
    channel_id = forms.CharField(label="شناسه کانال", max_length=64)
    category = forms.ModelChoiceField(
        label="دسته", queryset=Category.objects.order_by("name")
    )

    def clean_channel_id(self):
        value = (self.cleaned_data["channel_id"] or "").strip().lstrip("@")
        if not value:
            raise forms.ValidationError("شناسه کانال خالی است.")
        return value
