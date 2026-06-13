# Django Assessment Plan

## What the assignment is asking for
Build a Django API that accepts a start location and a finish location within the USA, then returns:

- The route between the two locations
- The best fuel stops along that route
- The total fuel cost, assuming 10 miles per gallon
- A map-ready representation of the route

The provided CSV is the fuel-price source. It contains station name, address, city, state, rack ID, and retail price, but no latitude/longitude.

The scope we should target is API only. No frontend, no tests, and no README unless you later ask for them.

## Recommended stack
Use Django 5.2.15 LTS. It is the stable long-term support choice and is a better fit than the newest feature release for this assessment.

Suggested supporting pieces:

- Django REST Framework for the API
- SQLite for persistence and caching during the assessment
- `requests` or `httpx` for external API calls
- A geocoding cache table so repeated lookups do not hit the external service again
- A route geometry format such as GeoJSON or encoded polyline

## Best external APIs to use
A practical low-cost setup is:

- Nominatim for geocoding start, finish, and fuel stations
- OSRM for routing and route geometry
- Leaflet only if a small frontend map is needed for the demo; otherwise the API can return map-ready geometry and Postman can show the JSON

This plan assumes free services only. No paid map or routing API key is required.

Why this combination works:

- Nominatim is free and suitable for converting addresses or city/state strings into coordinates
- OSRM is free, fast, and can return full route geometry in a single request
- Leaflet can render the returned geometry on a map if you want a simple visual demo

## Important data observations from the CSV
The CSV is not ready to use directly for routing because:

- There are no coordinates for any station
- Several stations appear more than once with different price values
- The prices are only fuel prices, not route or distance data

That means the first implementation step is to enrich the fuel-station data with coordinates and decide how to treat duplicate price rows.

## Proposed implementation approach
### 1. Normalize and import the fuel data
Create a model or import process that stores station records from the CSV.

Recommended fields:

- OPIS Truckstop ID
- Truckstop name
- Address
- City
- State
- Rack ID
- Retail price
- Latitude
- Longitude
- Normalized full address
- Geocoding status

Recommended handling for duplicate rows:

- Keep every raw CSV row for traceability, or
- Group by station identity and store a single effective price per station using the highest observed price

If you want the route recommendations to follow your instruction exactly, use the highest valid observed price per station.

### 2. Geocode and cache coordinates
Because the CSV has no coordinates, the app must geocode:

- Start location
- Finish location
- Each station in the fuel dataset

To keep the API fast, geocode once and cache the results locally. After the first run, route planning should use the cached coordinates and avoid repeated external geocoding calls.

### 3. Get the route geometry
Call OSRM with the start and finish coordinates to obtain:

- Total route distance
- Total route duration
- The route polyline or GeoJSON geometry

This should usually require one call to the routing API. If the route is broken into multiple legs for stop planning, keep the number of route API calls as low as possible.

### 4. Find optimal fuel stops
Vehicle range is 500 miles, so the route may require multiple stops.

A workable strategy is:

- Sample the route geometry and measure cumulative distance along the route
- Find stations within a corridor around the route, for example 10 to 25 miles from the path
- Restrict candidate stations to those that are reachable before fuel runs out
- Choose the cheapest feasible station for each leg, or use a dynamic-programming approach if you want a more globally optimal result

For a stronger assessment, I would prefer a graph or DP-style planner over a pure greedy choice, because it better matches the phrase “optimal location to fuel up.”

### 5. Calculate total fuel cost
Assume 10 mpg.

Formula:

- Gallons needed = route miles / 10
- Total cost = sum of gallons purchased at each stop multiplied by that station’s fuel price

If you want the model to represent topping up only what is needed to reach the next stop, the cost logic should reflect partial fills. If the assessment is simpler, it can assume full usable range is filled at each stop.

### 6. Return API response
The API response should include:

- Start and finish locations
- Route distance and duration
- Route geometry for mapping
- A list of fuel stops with coordinates, price, and stop order
- Total gallons used
- Total fuel cost
- Any warnings or assumptions used during planning

A good output format is JSON with GeoJSON geometry.

## Suggested API shape
Example endpoint:

- `POST /api/route-plan/`

Example request body:

```json
{
  "start_location": "Dallas, TX",
  "finish_location": "Atlanta, GA"
}
```

Example response fields:

```json
{
  "start_location": {"label": "Dallas, TX", "lat": 0, "lng": 0},
  "finish_location": {"label": "Atlanta, GA", "lat": 0, "lng": 0},
  "route": {
    "distance_miles": 0,
    "duration_minutes": 0,
    "geometry": {}
  },
  "fuel_stops": [
    {
      "order": 1,
      "name": "Station name",
      "address": "...",
      "city": "...",
      "state": "...",
      "price_per_gallon": 0,
      "lat": 0,
      "lng": 0,
      "distance_along_route_miles": 0
    }
  ],
  "fuel_summary": {
    "mpg": 10,
    "estimated_gallons": 0,
    "total_cost": 0
  }
}
```

## How to keep it fast
The assessment explicitly wants the API to return quickly.

To meet that requirement:

- Cache geocoding responses
- Cache route results for repeated origin/destination pairs
- Precompute station coordinates during import
- Avoid calling the routing API more than once per request whenever possible
- Use database indexes on station coordinates and normalized location fields

## What I still need from you
Please confirm these points before implementation:

1. Should start and finish be accepted as free text addresses, city/state names, or coordinates?
2. Do you want the output to be JSON only, or should I also prepare a simple map view for the Loom demo?
3. For duplicate CSV price rows, should I use the cheapest value, the average, or another rule?
4. Is it acceptable to cache geocoded results in the app database so the API stays fast?
5. Do you want the route to cover the contiguous US only, or all US territories as well?

## Risks to call out
- The CSV has no coordinates, so geocoding is mandatory
- Duplicate fuel prices may affect the final stop recommendation unless we agree on a pricing rule
- “Optimal” can mean cheapest, shortest detour, or a weighted balance of both, so that definition should be fixed early
- Free routing and geocoding APIs usually have rate limits, so caching is important

## My recommendation
Use Django 5.2.15 LTS, Django REST Framework, cached geocoding, OSRM for routing, and Nominatim for coordinate lookup. Keep the API JSON-first, return route geometry for map rendering, and make the stop-selection logic cost-aware with caching so the response stays fast.

## Info I may need from you later
Please add anything you already know or can confirm here. If you do not have some of these yet, I can still proceed with placeholders and we can fill them in later.

### Access and setup
- No API key is needed if we use the free stack in this plan
- Your preferred GitHub repo name or folder name if the code will be shared publicly
- Whether you want me to prepare environment variables in advance for keys and settings
- Any preferred Python version beyond "latest stable Django" compatibility

### Product decisions
- Whether the API should accept addresses, city/state pairs, ZIP codes, or coordinates
- Whether the output should be pure JSON only
- Whether the route should optimize for cheapest fuel only or a blend of cheapest fuel and minimal detour
- Whether duplicate CSV fuel rows should be deduplicated by highest price, average price, or latest row
- Whether the app should support only contiguous US locations or all US regions and territories
- Whether you want the Loom demo to focus on request flow, code structure, or both
- Any preferred response field names or JSON structure

### API key note
No API key is needed for the current plan.

If you later want a paid or higher-limit alternative, the likely keys would be:

- Google Maps Platform API key, if you want Google geocoding/routing/maps
- Mapbox access token, if you want Mapbox geocoding or routing
- Any other routing/geocoding provider key you specifically prefer
