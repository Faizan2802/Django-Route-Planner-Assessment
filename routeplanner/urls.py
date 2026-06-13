from django.urls import path

from .views import route_plan_view

urlpatterns = [
    path('api/route-plan/', route_plan_view, name='route-plan'),
]