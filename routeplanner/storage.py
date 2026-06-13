"""
storage.py - Database and Caching Layer

This file manages the SQLite database operations using Python's built-in sqlite3.
It handles two main responsibilities:
1. Data Ingestion: When the server starts, it parses the provided CSV of fuel prices,
   normalizes the data, and stores it in SQLite for fast querying.
2. Caching: It provides tables and functions to cache Geocoding results and Route 
   geometries so repeated queries do not hit external APIs, drastically improving 
   performance to under 1 second.
"""
from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from django.conf import settings

_BOOTSTRAPPED = False
_BOOTSTRAP_LOCK = threading.Lock()


def normalize_text(value: str | None) -> str:
    return ' '.join((value or '').split()).strip()


def make_cache_key(prefix: str, value: str) -> str:
    normalized = normalize_text(value).lower()
    digest = hashlib.sha1(normalized.encode('utf-8')).hexdigest()
    return f'{prefix}:{digest}'


def make_station_key(row: dict[str, str]) -> str:
    parts = [
        normalize_text(row.get('OPIS Truckstop ID')),
        normalize_text(row.get('Truckstop Name')),
        normalize_text(row.get('Address')),
        normalize_text(row.get('City')),
        normalize_text(row.get('State')),
        normalize_text(row.get('Rack ID')),
    ]
    digest_source = '|'.join(parts).lower()
    return hashlib.sha1(digest_source.encode('utf-8')).hexdigest()


def database_path() -> Path:
    return Path(settings.DATABASES['default']['NAME'])


def dataset_path() -> Path:
    return Path(settings.BASE_DIR) / 'fuel-prices-for-be-assessment.csv'


def get_connection() -> sqlite3.Connection:
    connection = sqlite3.connect(database_path(), timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys = ON')
    return connection


def ensure_schema() -> None:
    schema_sql = '''
    CREATE TABLE IF NOT EXISTS station_prices (
        station_key TEXT PRIMARY KEY,
        opis_truckstop_id TEXT NOT NULL,
        truckstop_name TEXT NOT NULL,
        address TEXT NOT NULL,
        city TEXT NOT NULL,
        state TEXT NOT NULL,
        rack_id TEXT NOT NULL,
        retail_price REAL NOT NULL,
        normalized_location TEXT NOT NULL,
        latitude REAL,
        longitude REAL,
        geocode_query TEXT,
        geocode_display_name TEXT,
        geocode_status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS geocode_cache (
        cache_key TEXT PRIMARY KEY,
        query_text TEXT NOT NULL,
        lat REAL NOT NULL,
        lon REAL NOT NULL,
        display_name TEXT,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS route_cache (
        cache_key TEXT PRIMARY KEY,
        start_query TEXT NOT NULL,
        finish_query TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE INDEX IF NOT EXISTS idx_station_prices_state_price
        ON station_prices(state, retail_price);
    CREATE INDEX IF NOT EXISTS idx_station_prices_state
        ON station_prices(state);
    '''

    with get_connection() as connection:
        connection.executescript(schema_sql)
        upgrade_cache_tables(connection)
        connection.commit()


def table_columns(connection: sqlite3.Connection, table_name: str) -> set[str]:
    rows = connection.execute(f'PRAGMA table_info({table_name})').fetchall()
    return {row['name'] for row in rows}


def add_column_if_missing(connection: sqlite3.Connection, table_name: str, column_definition: str) -> None:
    column_name = column_definition.split()[0]
    existing_columns = table_columns(connection, table_name)
    if column_name not in existing_columns:
        connection.execute(f'ALTER TABLE {table_name} ADD COLUMN {column_definition}')


def upgrade_cache_tables(connection: sqlite3.Connection) -> None:
    geocode_columns = table_columns(connection, 'geocode_cache')
    if geocode_columns:
        add_column_if_missing(connection, 'geocode_cache', 'query_text TEXT')
        add_column_if_missing(connection, 'geocode_cache', 'lat REAL')
        add_column_if_missing(connection, 'geocode_cache', 'lon REAL')
        add_column_if_missing(connection, 'geocode_cache', 'payload_json TEXT')
        add_column_if_missing(connection, 'geocode_cache', 'updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP')

        if 'raw_payload' in geocode_columns and 'payload_json' in geocode_columns:
            connection.execute(
                '''
                UPDATE geocode_cache
                   SET payload_json = COALESCE(payload_json, raw_payload)
                 WHERE payload_json IS NULL
                '''
            )

    route_columns = table_columns(connection, 'route_cache')
    if route_columns:
        add_column_if_missing(connection, 'route_cache', 'start_query TEXT')
        add_column_if_missing(connection, 'route_cache', 'finish_query TEXT')
        add_column_if_missing(connection, 'route_cache', 'payload_json TEXT')
        add_column_if_missing(connection, 'route_cache', 'updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP')

        if 'raw_payload' in route_columns and 'payload_json' in route_columns:
            connection.execute(
                '''
                UPDATE route_cache
                   SET payload_json = COALESCE(payload_json, raw_payload)
                 WHERE payload_json IS NULL
                '''
            )


def bootstrap() -> None:
    global _BOOTSTRAPPED

    if _BOOTSTRAPPED:
        return

    with _BOOTSTRAP_LOCK:
        if _BOOTSTRAPPED:
            return

        ensure_schema()
        import_station_catalog()
        _BOOTSTRAPPED = True


def import_station_catalog() -> None:
    with get_connection() as connection:
        existing_count = connection.execute('SELECT COUNT(1) FROM station_prices').fetchone()[0]
        if existing_count:
            return

        with dataset_path().open('r', encoding='utf-8-sig', newline='') as handle:
            reader = csv.DictReader(handle)
            for raw_row in reader:
                row = {key: normalize_text(value) for key, value in raw_row.items()}

                try:
                    price = float(row['Retail Price'])
                except (KeyError, TypeError, ValueError):
                    continue

                station_key = make_station_key(row)
                normalized_location = ', '.join(
                    part for part in [row.get('City', ''), row.get('State', '')] if part
                )

                existing_row = connection.execute(
                    'SELECT retail_price FROM station_prices WHERE station_key = ?',
                    (station_key,),
                ).fetchone()

                if existing_row:
                    if price <= float(existing_row['retail_price']):
                        continue

                    connection.execute(
                        '''
                        UPDATE station_prices
                           SET opis_truckstop_id = ?,
                               truckstop_name = ?,
                               address = ?,
                               city = ?,
                               state = ?,
                               rack_id = ?,
                               retail_price = ?,
                               normalized_location = ?,
                               updated_at = CURRENT_TIMESTAMP
                         WHERE station_key = ?
                        ''',
                        (
                            row.get('OPIS Truckstop ID', ''),
                            row.get('Truckstop Name', ''),
                            row.get('Address', ''),
                            row.get('City', ''),
                            row.get('State', ''),
                            row.get('Rack ID', ''),
                            price,
                            normalized_location,
                            station_key,
                        ),
                    )
                else:
                    connection.execute(
                        '''
                        INSERT INTO station_prices (
                            station_key,
                            opis_truckstop_id,
                            truckstop_name,
                            address,
                            city,
                            state,
                            rack_id,
                            retail_price,
                            normalized_location
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ''',
                        (
                            station_key,
                            row.get('OPIS Truckstop ID', ''),
                            row.get('Truckstop Name', ''),
                            row.get('Address', ''),
                            row.get('City', ''),
                            row.get('State', ''),
                            row.get('Rack ID', ''),
                            price,
                            normalized_location,
                        ),
                    )

            connection.commit()


def fetch_all(query: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
    with get_connection() as connection:
        cursor = connection.execute(query, tuple(params))
        return [dict(row) for row in cursor.fetchall()]


def fetch_one(query: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
    with get_connection() as connection:
        row = connection.execute(query, tuple(params)).fetchone()
        return dict(row) if row else None


def get_geocode_cache(cache_key: str) -> dict[str, Any] | None:
    row = fetch_one('SELECT * FROM geocode_cache WHERE cache_key = ?', (cache_key,))
    if not row:
        return None

    payload_text = row.get('payload_json') or row.get('raw_payload') or '{}'
    payload = json.loads(payload_text)
    payload['query_text'] = row.get('query_text') or row.get('query')
    payload['lat'] = row.get('lat') if row.get('lat') is not None else row.get('latitude')
    payload['lon'] = row.get('lon') if row.get('lon') is not None else row.get('longitude')
    payload['display_name'] = row.get('display_name')
    return payload


def save_geocode_cache(
    cache_key: str,
    query_text: str,
    latitude: float,
    longitude: float,
    display_name: str | None,
    payload: dict[str, Any],
) -> None:
    with get_connection() as connection:
        existing_columns = table_columns(connection, 'geocode_cache')
        if 'query_text' in existing_columns:
            connection.execute(
                '''
                INSERT INTO geocode_cache (cache_key, query_text, lat, lon, display_name, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    query_text = excluded.query_text,
                    lat = excluded.lat,
                    lon = excluded.lon,
                    display_name = excluded.display_name,
                    payload_json = excluded.payload_json,
                    updated_at = CURRENT_TIMESTAMP
                ''',
                (
                    cache_key,
                    query_text,
                    latitude,
                    longitude,
                    display_name,
                    json.dumps(payload),
                ),
            )
        else:
            connection.execute(
                '''
                INSERT INTO geocode_cache (cache_key, query, latitude, longitude, display_name, raw_payload)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    query = excluded.query,
                    latitude = excluded.latitude,
                    longitude = excluded.longitude,
                    display_name = excluded.display_name,
                    raw_payload = excluded.raw_payload
                ''',
                (
                    cache_key,
                    query_text,
                    latitude,
                    longitude,
                    display_name,
                    json.dumps(payload),
                ),
            )
        connection.commit()


def get_route_cache(cache_key: str) -> dict[str, Any] | None:
    row = fetch_one('SELECT * FROM route_cache WHERE cache_key = ?', (cache_key,))
    if not row:
        return None

    payload_text = row.get('payload_json') or row.get('raw_payload') or '{}'
    return json.loads(payload_text)


def save_route_cache(cache_key: str, start_query: str, finish_query: str, payload: dict[str, Any]) -> None:
    with get_connection() as connection:
        existing_columns = table_columns(connection, 'route_cache')
        if 'start_query' in existing_columns:
            connection.execute(
                '''
                INSERT INTO route_cache (cache_key, start_query, finish_query, payload_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    start_query = excluded.start_query,
                    finish_query = excluded.finish_query,
                    payload_json = excluded.payload_json,
                    updated_at = CURRENT_TIMESTAMP
                ''',
                (cache_key, start_query, finish_query, json.dumps(payload)),
            )
        else:
            connection.execute(
                '''
                INSERT INTO route_cache (cache_key, query, raw_payload)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    query = excluded.query,
                    raw_payload = excluded.raw_payload
                ''',
                (cache_key, f'{start_query}::{finish_query}', json.dumps(payload)),
            )
        connection.commit()


def update_station_coordinates(
    station_key: str,
    latitude: float,
    longitude: float,
    geocode_query: str,
    geocode_display_name: str | None,
) -> None:
    with get_connection() as connection:
        connection.execute(
            '''
            UPDATE station_prices
               SET latitude = ?,
                   longitude = ?,
                   geocode_query = ?,
                   geocode_display_name = ?,
                   geocode_status = 'resolved',
                   updated_at = CURRENT_TIMESTAMP
             WHERE station_key = ?
            ''',
            (
                latitude,
                longitude,
                geocode_query,
                geocode_display_name,
                station_key,
            ),
        )
        connection.commit()


def get_station_rows_for_states(states: Iterable[str], per_state_limit: int = 8) -> list[sqlite3.Row]:
    state_list = [normalize_text(state).upper() for state in states if normalize_text(state)]
    if not state_list:
        return []

    rows: list[sqlite3.Row] = []
    with get_connection() as connection:
        for state in state_list:
            state_rows = connection.execute(
                '''
                SELECT *
                  FROM station_prices
                 WHERE UPPER(state) = ?
                 ORDER BY retail_price ASC, truckstop_name ASC
                 LIMIT ?
                ''',
                (state, per_state_limit),
            ).fetchall()
            rows.extend(state_rows)

    return rows


def get_cheapest_station_rows(limit: int = 30) -> list[sqlite3.Row]:
    with get_connection() as connection:
        return connection.execute(
            '''
            SELECT *
              FROM station_prices
             ORDER BY retail_price ASC, state ASC, truckstop_name ASC
             LIMIT ?
            ''',
            (limit,),
        ).fetchall()
