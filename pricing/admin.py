from django.contrib import admin

from .models import Listing, Observation, Series, Variant


class AuditAdmin(admin.ModelAdmin):
    """Read-only operational views keep changes on the validated ingestion path."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Series)
class SeriesAdmin(AuditAdmin):
    list_display = ("key", "name", "mode")
    list_filter = ("mode",)


@admin.register(Variant)
class VariantAdmin(AuditAdmin):
    list_display = ("key", "series", "size", "chip", "memory", "storage", "color")
    list_filter = ("mode", "chip")
    search_fields = ("key", "apple_part_number")


@admin.register(Listing)
class ListingAdmin(AuditAdmin):
    list_display = ("listing_id", "platform", "shop", "variant", "price_fen", "active", "version", "observed_at")
    list_filter = ("mode", "active", "platform")
    search_fields = ("shop", "listing_id")


@admin.register(Observation)
class ObservationAdmin(AuditAdmin):
    list_display = ("observed_at", "run_id", "listing", "status", "reason")
    list_filter = ("status",)
    search_fields = ("run_id", "listing__listing_id", "reason")
