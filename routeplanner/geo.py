"""
geo.py - External API Integrations

This file handles all external HTTP requests to free, open-source routing APIs.
- Nominatim: Used for Geocoding (turning city strings into lat/lng coordinates).
- OSRM: Used for Routing (getting the map geometry and total distance).

CRITICAL FEATURE: To ensure lightning-fast responses and prevent rate limits, 
every function here checks the local SQLite cache (via storage.py) *before* 
making an external HTTP request.
"""
from __future__ import annotations

from typing import Any

import requests

from . import storage

USER_AGENT = 'faizan-django-assessment/1.0'
NOMINATIM_SEARCH_URL = 'https://nominatim.openstreetmap.org/search'
NOMINATIM_REVERSE_URL = 'https://nominatim.openstreetmap.org/reverse'
OSRM_ROUTE_URL = 'https://router.project-osrm.org/route/v1/driving'

SESSION = requests.Session()
SESSION.headers.update({'User-Agent': USER_AGENT})


def _request_json(url: str, params: dict[str, Any]) -> dict | list | None:
    response = SESSION.get(url, params=params, timeout=20)
    response.raise_for_status()
    return response.json()


def _build_geocode_payload(result: dict[str, Any]) -> dict[str, Any]:
    address = result.get('address') or {}
    return {
        'latitude': float(result['lat']),
        'longitude': float(result['lon']),
        'display_name': result.get('display_name'),
        'city': address.get('city') or address.get('town') or address.get('village') or address.get('hamlet'),
        'state': address.get('state') or address.get('region'),
        'country': address.get('country'),
        'raw': result,
    }


def geocode_text(query: str) -> dict[str, Any] | None:
    normalized = storage.normalize_text(query)
    cache_key = storage.make_cache_key('geocode', normalized)
    cached = storage.get_geocode_cache(cache_key)
    if cached:
        return {
            'latitude': cached.get('latitude'),
            'longitude': cached.get('longitude'),
            'display_name': cached.get('display_name'),
            'city': cached.get('city'),
            'state': cached.get('state'),
            'country': cached.get('country'),
            'raw': cached.get('raw'),
        }

    search_queries = [normalized]
    upper_query = normalized.upper()
    if 'USA' not in upper_query and 'UNITED STATES' not in upper_query:
        search_queries.append(f'{normalized}, USA')

    for search_query in search_queries:
        try:
            results = _request_json(
                NOMINATIM_SEARCH_URL,
                {
                    'q': search_query,
                    'format': 'jsonv2',
                    'limit': 1,
                    'addressdetails': 1,
                    'countrycodes': 'us',
                },
            )
        except requests.RequestException:
            continue

        if not results:
            continue

        result = results[0]
        payload = _build_geocode_payload(result)
        storage.save_geocode_cache(
            cache_key,
            search_query,
            payload['latitude'],
            payload['longitude'],
            payload['display_name'],
            payload,
        )
        return payload

    return None


def reverse_geocode_state(latitude: float, longitude: float) -> str | None:
    cache_key = storage.make_cache_key('reverse', f'{latitude:.3f}:{longitude:.3f}')
    cached = storage.get_geocode_cache(cache_key)
    if cached:
        return cached.get('state')

    try:
        result = _request_json(
            NOMINATIM_REVERSE_URL,
            {
                'lat': latitude,
                'lon': longitude,
                'format': 'jsonv2',
                'addressdetails': 1,
                'zoom': 5,
            },
        )
    except requests.RequestException:
        return None

    if not isinstance(result, dict):
        return None

    address = result.get('address') or {}
    payload = {
        'latitude': latitude,
        'longitude': longitude,
        'display_name': result.get('display_name'),
        'city': address.get('city') or address.get('town') or address.get('village'),
        'state': address.get('state') or address.get('region'),
        'country': address.get('country'),
        'raw': result,
    }
    storage.save_geocode_cache(
        cache_key,
        f'{latitude:.3f},{longitude:.3f}',
        latitude,
        longitude,
        payload['display_name'],
        payload,
    )
    return payload.get('state')


def fetch_route(start_latitude: float, start_longitude: float, finish_latitude: float, finish_longitude: float) -> dict[str, Any]:
    cache_key = storage.make_cache_key(
        'route',
        f'{start_latitude:.4f}:{start_longitude:.4f}:{finish_latitude:.4f}:{finish_longitude:.4f}',
    )
    cached = storage.get_route_cache(cache_key)
    if cached:
        return cached

    route_url = (
        f'{OSRM_ROUTE_URL}/{start_longitude:.6f},{start_latitude:.6f};'
        f'{finish_longitude:.6f},{finish_latitude:.6f}'
    )

    try:
        response = _request_json(
            route_url,
            {
                'overview': 'full',
                'geometries': 'geojson',
                'steps': 'false',
            },
        )
    except requests.RequestException as exc:
        raise RuntimeError('Unable to reach the routing service.') from exc

    if not isinstance(response, dict) or response.get('code') != 'Ok' or not response.get('routes'):
        raise RuntimeError('No driving route was returned for the provided locations.')

    route = response['routes'][0]
    geometry = route.get('geometry') or {}
    coordinates = geometry.get('coordinates') or []

    payload = {
        'distance_miles': round(float(route['distance']) / 1609.344, 3),
        'duration_minutes': round(float(route['duration']) / 60.0, 3),
        'geometry': {
            'type': geometry.get('type', 'LineString'),
            'coordinates': coordinates,
        },
    }
    storage.save_route_cache(
        cache_key,
        f'{start_latitude:.6f},{start_longitude:.6f}',
        f'{finish_latitude:.6f},{finish_longitude:.6f}',
        payload,
    )
    return payload