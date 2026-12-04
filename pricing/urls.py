from django.urls import path

from . import views

urlpatterns = [
    path("series", views.series_list, name="series-list"),
    path("series/<slug:series_id>/variants", views.series_variants, name="series-variants"),
    path("variants/<slug:variant_id>/offers", views.variant_offers, name="variant-offers"),
    path("offers/<int:offer_id>/destination", views.destination, name="offer-destination"),
    path("recognized-offers/<int:offer_id>/destination", views.recognized_destination,
         name="recognized-offer-destination"),
]
