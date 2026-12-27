# Routes tab backend

Plans the day's visits on the least petrol, records trips and works out the petrol cost for the Signal Board's Routes tab.

- `planner.py` picks and orders the places. `python3 test_planner.py` compares it with every possible answer on small maps.
- `server.py` is the API (standard library only, SQLite in `data/routes.db`). The header comment explains who may read what.
- `build_map.sh` builds the Karachi motorbike road map for OSRM. It needs `osrm/karachi.osm.pbf`, cut from the free
  Geofabrik Pakistan file with `osmium extract -b 66.6,24.65,67.75,25.45`. Expressways and the M-9 are left out, because motorbikes are not allowed on them.
- `docker-compose.yml` runs both. `routes.env` next to it holds `TEAM_HASH`, `BOSS_HASH` (sha256 of the codes) and `ORIGINS`.
- The boss code itself is in `.env` here, which is never committed.

Exact trails are deleted after 60 days. Distances, costs and visits stay until a trip is deleted.
