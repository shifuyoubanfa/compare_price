from django.db import models


class Mode(models.TextChoices):
    DEMO = "demo", "演示"
    LIVE = "live", "实采"


class Series(models.Model):
    mode = models.CharField(max_length=4, choices=Mode.choices)
    key = models.SlugField()
    name = models.CharField(max_length=100)
    note = models.CharField(max_length=200, blank=True)
    color = models.CharField(max_length=40, blank=True)
    image = models.SlugField(blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["mode", "key"], name="unique_series_key")]
        ordering = ["key"]

    def __str__(self):
        return f"{self.name} ({self.mode})"


class Variant(models.Model):
    mode = models.CharField(max_length=4, choices=Mode.choices)
    series = models.ForeignKey(Series, related_name="variants", on_delete=models.PROTECT)
    key = models.SlugField(max_length=100)
    size = models.CharField(max_length=30)
    chip = models.CharField(max_length=40)
    memory = models.CharField(max_length=20)
    storage = models.CharField(max_length=20)
    color = models.CharField(max_length=40)
    details = models.CharField(max_length=150, blank=True)
    keywords = models.JSONField(default=list)
    apple_part_number = models.CharField(max_length=9, blank=True, default="")
    apple_part_source_url = models.URLField(max_length=2048, blank=True, default="")
    apple_part_summary_url = models.URLField(max_length=2048, blank=True, default="")
    apple_part_evidence = models.TextField(blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["mode", "key"], name="unique_variant_key"),
            models.UniqueConstraint(fields=["mode", "apple_part_number"], condition=~models.Q(apple_part_number=""),
                                    name="unique_apple_part_per_mode"),
            models.CheckConstraint(condition=(models.Q(apple_part_number="", apple_part_source_url="")
                                   | (~models.Q(apple_part_number="") & ~models.Q(apple_part_source_url=""))),
                                   name="apple_part_has_source"),
            models.UniqueConstraint(
                fields=["series", "size", "chip", "memory", "storage", "color", "details"],
                name="unique_exact_configuration",
            ),
        ]

    def __str__(self):
        return f"{self.series.name} {self.key}"


class Listing(models.Model):
    mode = models.CharField(max_length=4, choices=Mode.choices)
    platform = models.CharField(max_length=16)
    listing_id = models.CharField(max_length=140)
    source_variant = models.CharField(max_length=140, blank=True, default="")
    variant = models.ForeignKey(Variant, null=True, blank=True, on_delete=models.PROTECT)
    shop = models.CharField(max_length=200, blank=True)
    url = models.URLField(max_length=2048, blank=True)
    price_fen = models.PositiveBigIntegerField(null=True, blank=True)
    observed_at = models.DateTimeField(null=True, blank=True)
    active = models.BooleanField(default=False)
    version = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["mode", "platform", "listing_id", "source_variant"], name="unique_store_listing"
            ),
            models.CheckConstraint(
                condition=models.Q(active=False) | (
                    models.Q(variant__isnull=False, observed_at__isnull=False, price_fen__isnull=False)
                    & models.Q(price_fen__gt=0) & ~models.Q(shop="")
                ),
                name="active_listing_has_quote",
            ),
        ]
        indexes = [models.Index(fields=["mode", "variant", "active", "observed_at"])]

    def __str__(self):
        return f"{self.platform}/{self.listing_id} {self.shop}"


class Observation(models.Model):
    digest = models.CharField(max_length=64, unique=True)
    listing = models.ForeignKey(Listing, null=True, blank=True, on_delete=models.PROTECT)
    run_id = models.CharField(max_length=160, db_index=True)
    observed_at = models.DateTimeField(db_index=True)
    evidence_path = models.TextField(blank=True)
    record = models.JSONField()
    status = models.CharField(max_length=20)
    reason = models.CharField(max_length=255, blank=True)


class RecognizedOffer(models.Model):
    listing = models.OneToOneField(Listing, on_delete=models.CASCADE, related_name="recognized_offer")
    observation = models.OneToOneField(Observation, on_delete=models.CASCADE, related_name="recognized_offer")
    series = models.ForeignKey(Series, on_delete=models.PROTECT, related_name="recognized_offers")
    variant = models.ForeignKey(Variant, null=True, blank=True, on_delete=models.PROTECT)
    price_fen = models.PositiveBigIntegerField()
    price_kind = models.CharField(max_length=16)
    price_text = models.CharField(max_length=500)
    conditions = models.JSONField(default=list)
    title = models.CharField(max_length=500)
    shop = models.CharField(max_length=200, blank=True)
    attrs = models.JSONField(default=dict)
    color = models.CharField(max_length=40, blank=True)
    ambiguous = models.BooleanField()
