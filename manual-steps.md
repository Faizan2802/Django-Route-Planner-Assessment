# Manual Steps

1. Run `python manage.py runserver` from `/Users/faizan/Assessment`.
   - Why: this starts the API and automatically bootstraps the SQLite tables plus the CSV import on startup.

2. If you want a clean local reset, delete `db.sqlite3` and start the server again.
   - Why: the app rebuilds the local SQLite cache and reloads the fuel CSV automatically.

3. Send a `POST` request to `http://127.0.0.1:8000/api/route-plan/` in Postman.
   - Why: this is the only endpoint needed for the assessment and the Loom demo.

4. Use this JSON body in Postman:

   ```json
   {
     "start_location": "Dallas, TX",
     "finish_location": "Atlanta, GA"
   }
   ```

   - Why: the API only requires start and finish locations; `mpg` and `max_range_miles` are optional and default to 10 and 500.

5. Set the request header `Content-Type: application/json`.
   - Why: the API expects JSON input.
