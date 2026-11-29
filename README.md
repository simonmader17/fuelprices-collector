# fuelprices-collector

Collects Super 95 (`SUP`) prices for four gas stations around St. Pölten from the official [E-Control fuel price API](https://api.e-control.at/sprit/1.0/doc/) and writes them to the `fuelprices` table in PostgreSQL. It runs continuously and collects every 30 minutes (at :00 and :30); `--once` (or `RUN_ONCE=1`) collects once and exits.

Part of the fuelprices stack, together with [fuelprices-api](https://github.com/simonmader17/fuelprices-api), [fuelprices-svelte](https://github.com/simonmader17/fuelprices-svelte) and [fuelprices-bot](https://github.com/simonmader17/fuelprices-bot).

## How prices are queried

The E-Control API has no lookup by station id. A search by address returns the 10 nearest stations, but only the 5 cheapest of them (more on ties) have a price. A station that is more expensive than 5 of its neighbours therefore has no price in that response.

So the collector queries a list of points (`PROBES`) that are chosen so the stations rank as high as possible among their neighbours (e.g. east of BP Böheimkirchen instead of right at it, where the cheap stations of St. Pölten are among the 10 nearest). It uses every price in every response, so one query can cover several stations. If a station still has no price, the points in `FALLBACK_PROBES` are tried. Closed stations are included (they still report their price). The log shows each station's rank per query and how many cents it may rise before it drops out of the priced ones. If a station's headroom is often near zero, its query points should be moved.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | – (required) | Postgres `host:port`, e.g. `db:5432` |
| `DATABASE_USERNAME` | `fuelprices` | Postgres user |
| `DATABASE_PASSWORD` | `fuelprices` | Postgres password |

The database name is `fuelprices`. The table is created by fuelprices-api.

## Run locally

```sh
pip install requests psycopg2-binary
DATABASE_URL=localhost:5432 python3 -u fuelprices-collector.py --once
```

## Docker

GitHub Actions builds the image on every push to `main` and publishes it to `ghcr.io/simonmader17/fuelprices-collector` (tags `latest` and `sha-<commit>`).

```sh
docker compose pull
docker compose up -d
```

To build the image locally instead: `docker build -t ghcr.io/simonmader17/fuelprices-collector .`

See [`compose.yaml`](compose.yaml).
