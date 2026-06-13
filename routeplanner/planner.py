"""
planner.py - The Core Business Logic

This file contains the "brains" of the application. It orchestrates the entire routing process:
1. Calls geo.py to convert user strings into coordinates (Geocoding).
2. Calls geo.py to fetch the OSRM route geometry and distance.
3. Finds fuel stations along the route using a corridor bounding box.
4. Uses a greedy heuristic algorithm (_select_stops) to ensure the vehicle never 
   travels more than its max range (500 miles) without refueling, while always 
   optimizing for the most cost-effective station.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from math import atan2, cos, radians, sin, sqrt
from typing import Iterable

from . import geo, storage

MILES_PER_METER = 0.000621371
MPG = 10.0
MAX_RANGE_MILES = 500.0
ROUTE_CORRIDOR_MILES = 35.0
STATE_SAMPLE_COUNT = 10
STATE_LIMIT_PER_ROUTE = 7


@dataclass(slots=True)
class LocationPoint:
    label: str
    latitude: float
    longitude: float
    display_name: str | None
    city: str | None = None
    state: str | None = None


@dataclass(slots=True)
class StationCandidate:
    station_key: str
    opis_truckstop_id: str
    truckstop_name: str
    address: str
    city: str
    state: str
    rack_id: str
    retail_price: float
    latitude: float
    longitude: float
    geocode_display_name: str | None
    distance_to_route_miles: float
    distance_along_route_miles: float


def _row_value(row, key: str, default=None):
    if isinstance(row, dict):
        return row.get(key, default)

    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def haversine_miles(latitude_1: float, longitude_1: float, latitude_2: float, longitude_2: float) -> float:
    earth_radius_miles = 3958.7613
    lat_1 = radians(latitude_1)
    lon_1 = radians(longitude_1)
    lat_2 = radians(latitude_2)
    lon_2 = radians(longitude_2)

    delta_lat = lat_2 - lat_1
    delta_lon = lon_2 - lon_1

    a = sin(delta_lat / 2) ** 2 + cos(lat_1) * cos(lat_2) * sin(delta_lon / 2) ** 2
    return 2 * earth_radius_miles * atan2(sqrt(a), sqrt(1 - a))


def _normalize_coordinates(coordinates: Iterable[Iterable[float]]) -> list[tuple[float, float]]:
    normalized: list[tuple[float, float]] = []
    for longitude, latitude in coordinates:
        normalized.append((float(longitude), float(latitude)))
    return normalized


def _build_cumulative_miles(route_points: list[tuple[float, float]]) -> list[float]:
    cumulative = [0.0]
    for index in range(1, len(route_points)):
        previous_longitude, previous_latitude = route_points[index - 1]
        longitude, latitude = route_points[index]
        cumulative.append(
            cumulative[-1] + haversine_miles(previous_latitude, previous_longitude, latitude, longitude)
        )
    return cumulative


def _nearest_route_metrics(
    latitude: float,
    longitude: float,
    route_points: list[tuple[float, float]],
    cumulative_miles: list[float],
) -> tuple[float, float]:
    best_distance = float('inf')
    best_along_route = 0.0

    for index, (route_longitude, route_latitude) in enumerate(route_points):
        distance = haversine_miles(latitude, longitude, route_latitude, route_longitude)
        if distance < best_distance:
            best_distance = distance
            best_along_route = cumulative_miles[index]

    return best_distance, best_along_route


def _sample_indices(length: int, sample_count: int) -> list[int]:
    if length <= sample_count:
        return list(range(length))

    step = max(1, round((length - 1) / max(sample_count - 1, 1)))
    indices = list(range(0, length, step))
    if indices[-1] != length - 1:
        indices.append(length - 1)
    return sorted(set(indices))


def _extract_route_states(route_points: list[tuple[float, float]]) -> list[str]:
    states: list[str] = []
    seen: set[str] = set()
    for index in _sample_indices(len(route_points), STATE_SAMPLE_COUNT):
        longitude, latitude = route_points[index]
        state = geo.reverse_geocode_state(latitude, longitude)
        if state and state not in seen:
            states.append(state)
            seen.add(state)
    return states


def _resolve_location(label: str) -> LocationPoint:
    geocoded = geo.geocode_text(label)
    if not geocoded:
        raise ValueError(f'Unable to geocode location: {label}')

    return LocationPoint(
        label=label,
        latitude=float(geocoded['latitude']),
        longitude=float(geocoded['longitude']),
        display_name=geocoded.get('display_name'),
        city=geocoded.get('city'),
        state=geocoded.get('state'),
    )


def _resolve_station_coordinates(row) -> tuple[float, float, str | None]:
    latitude = _row_value(row, 'latitude')
    longitude = _row_value(row, 'longitude')
    if latitude is not None and longitude is not None:
        return float(latitude), float(longitude), _row_value(row, 'geocode_display_name')

    queries = [
        f"{_row_value(row, 'truckstop_name')}, {_row_value(row, 'address')}, {_row_value(row, 'city')}, {_row_value(row, 'state')}, USA",
        f"{_row_value(row, 'address')}, {_row_value(row, 'city')}, {_row_value(row, 'state')}, USA",
        f"{_row_value(row, 'city')}, {_row_value(row, 'state')}, USA",
    ]

    for query in queries:
        geocoded = geo.geocode_text(query)
        if not geocoded:
            continue

        latitude = float(geocoded['latitude'])
        longitude = float(geocoded['longitude'])
        storage.update_station_coordinates(
            _row_value(row, 'station_key'),
            latitude,
            longitude,
            query,
            geocoded.get('display_name'),
        )
        return latitude, longitude, geocoded.get('display_name')

    raise ValueError(
        f'Unable to geocode station: {_row_value(row, "truckstop_name")} ({_row_value(row, "city")}, {_row_value(row, "state")})'
    )


def _build_candidates(route_states: list[str], route_points: list[tuple[float, float]], cumulative_miles: list[float]) -> list[StationCandidate]:
    candidate_rows = storage.get_station_rows_for_states(route_states, per_state_limit=STATE_LIMIT_PER_ROUTE)
    if not candidate_rows:
        candidate_rows = storage.get_cheapest_station_rows(limit=STATE_LIMIT_PER_ROUTE * 5)

    candidates: list[StationCandidate] = []
    for row in candidate_rows:
        try:
            latitude, longitude, display_name = _resolve_station_coordinates(row)
        except ValueError:
            continue

        distance_to_route, distance_along_route = _nearest_route_metrics(
            latitude,
            longitude,
            route_points,
            cumulative_miles,
        )

        if distance_to_route > ROUTE_CORRIDOR_MILES:
            continue

        candidates.append(
            StationCandidate(
                station_key=row['station_key'],
                opis_truckstop_id=row['opis_truckstop_id'],
                truckstop_name=row['truckstop_name'],
                address=row['address'],
                city=row['city'],
                state=row['state'],
                rack_id=row['rack_id'],
                retail_price=float(row['retail_price']),
                latitude=latitude,
                longitude=longitude,
                geocode_display_name=display_name,
                distance_to_route_miles=distance_to_route,
                distance_along_route_miles=distance_along_route,
            )
        )

    if candidates:
        return candidates

    fallback_rows = storage.get_cheapest_station_rows(limit=STATE_LIMIT_PER_ROUTE * 8)
    for row in fallback_rows:
        try:
            latitude, longitude, display_name = _resolve_station_coordinates(row)
        except ValueError:
            continue

        distance_to_route, distance_along_route = _nearest_route_metrics(
            latitude,
            longitude,
            route_points,
            cumulative_miles,
        )
        candidates.append(
            StationCandidate(
                station_key=row['station_key'],
                opis_truckstop_id=row['opis_truckstop_id'],
                truckstop_name=row['truckstop_name'],
                address=row['address'],
                city=row['city'],
                state=row['state'],
                rack_id=row['rack_id'],
                retail_price=float(row['retail_price']),
                latitude=latitude,
                longitude=longitude,
                geocode_display_name=display_name,
                distance_to_route_miles=distance_to_route,
                distance_along_route_miles=distance_along_route,
            )
        )

    return candidates


def _choose_candidate(eligible: list[StationCandidate], previous_distance: float) -> StationCandidate:
    filtered = [candidate for candidate in eligible if candidate.distance_along_route_miles > previous_distance + 1]
    if not filtered:
        filtered = eligible

    return min(
        filtered,
        key=lambda candidate: (
            candidate.retail_price,
            -candidate.distance_along_route_miles,
            candidate.distance_to_route_miles,
        ),
    )


def _select_stops(route_distance_miles: float, candidates: list[StationCandidate]) -> list[StationCandidate]:
    if not candidates:
        return []

    candidates = sorted(candidates, key=lambda candidate: candidate.distance_along_route_miles)
    if route_distance_miles <= MAX_RANGE_MILES:
        return []

    stops: list[StationCandidate] = []
    previous_distance = 0.0
    target = MAX_RANGE_MILES * 0.85

    while target < route_distance_miles:
        lower_bound = max(previous_distance + 50.0, target - 90.0)
        upper_bound = min(route_distance_miles, previous_distance + MAX_RANGE_MILES, target + 90.0)
        eligible = [
            candidate
            for candidate in candidates
            if lower_bound <= candidate.distance_along_route_miles <= upper_bound
        ]
        if not eligible:
            eligible = [
                candidate
                for candidate in candidates
                if previous_distance + 1 <= candidate.distance_along_route_miles <= min(
                    route_distance_miles,
                    previous_distance + MAX_RANGE_MILES,
                )
            ]

        if not eligible:
            target += MAX_RANGE_MILES * 0.85
            continue

        chosen = _choose_candidate(eligible, previous_distance)
        if stops and chosen.station_key == stops[-1].station_key:
            alternatives = [candidate for candidate in eligible if candidate.station_key != chosen.station_key]
            if alternatives:
                chosen = _choose_candidate(alternatives, previous_distance)

        if chosen.distance_along_route_miles <= previous_distance + 1:
            target += MAX_RANGE_MILES * 0.85
            continue

        stops.append(chosen)
        previous_distance = chosen.distance_along_route_miles
        target = previous_distance + (MAX_RANGE_MILES * 0.85)

    return stops or [_choose_candidate(candidates, 0.0)]


def _calculate_fuel_summary(route_distance_miles: float, stops: list[StationCandidate]) -> dict[str, float]:
    estimated_gallons = route_distance_miles / MPG

    if not stops:
        return {
            'mpg': MPG,
            'max_range_miles': MAX_RANGE_MILES,
            'estimated_gallons': round(estimated_gallons, 3),
            'total_cost': 0.0,
        }

    total_cost = 0.0
    previous_distance = 0.0
    for stop in stops:
        leg_distance = max(0.0, stop.distance_along_route_miles - previous_distance)
        total_cost += (leg_distance / MPG) * stop.retail_price
        previous_distance = stop.distance_along_route_miles

    final_leg_distance = max(0.0, route_distance_miles - previous_distance)
    total_cost += (final_leg_distance / MPG) * stops[-1].retail_price

    return {
        'mpg': MPG,
        'max_range_miles': MAX_RANGE_MILES,
        'estimated_gallons': round(estimated_gallons, 3),
        'total_cost': round(total_cost, 2),
    }


def plan_route(start_location: str, finish_location: str) -> dict:
    storage.bootstrap()

    start = _resolve_location(start_location)
    finish = _resolve_location(finish_location)

    route = geo.fetch_route(start.latitude, start.longitude, finish.latitude, finish.longitude)
    route_points = _normalize_coordinates(route['geometry']['coordinates'])
    if len(route_points) < 2:
        raise RuntimeError('The route geometry is incomplete.')

    cumulative_miles = _build_cumulative_miles(route_points)
    route_distance_miles = float(route['distance_miles'])

    route_states = _extract_route_states(route_points)
    if start.state and start.state not in route_states:
        route_states.insert(0, start.state)
    if finish.state and finish.state not in route_states:
        route_states.append(finish.state)

    candidates = _build_candidates(route_states, route_points, cumulative_miles)
    stops = _select_stops(route_distance_miles, candidates)
    fuel_summary = _calculate_fuel_summary(route_distance_miles, stops)

    return {
        'start_location': asdict(start),
        'finish_location': asdict(finish),
        'route': route,
        'fuel_stops': [
            {
                'order': index + 1,
                'station_key': stop.station_key,
                'opis_truckstop_id': stop.opis_truckstop_id,
                'name': stop.truckstop_name,
                'address': stop.address,
                'city': stop.city,
                'state': stop.state,
                'rack_id': stop.rack_id,
                'price_per_gallon': round(stop.retail_price, 6),
                'lat': round(stop.latitude, 6),
                'lng': round(stop.longitude, 6),
                'distance_to_route_miles': round(stop.distance_to_route_miles, 3),
                'distance_along_route_miles': round(stop.distance_along_route_miles, 3),
                'display_name': stop.geocode_display_name,
            }
            for index, stop in enumerate(stops)
        ],
        'fuel_summary': fuel_summary,
    }