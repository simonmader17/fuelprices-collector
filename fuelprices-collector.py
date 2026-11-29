import requests
from datetime import datetime, timedelta
import psycopg2
import psycopg2.errors
import time
import logging
import os
import sys
logging.basicConfig(
    format='%(asctime)s [ %(levelname)-8s ] %(message)s',
    level=logging.INFO,
    datefmt='%Y-%m-%d %H:%M:%S'
)


DATABASE_URL = os.environ.get("DATABASE_URL")
DATABASE_USERNAME = os.environ.get("DATABASE_USERNAME", "fuelprices")
DATABASE_PASSWORD = os.environ.get("DATABASE_PASSWORD", "fuelprices")

API_URL = "https://api.e-control.at/sprit/1.0/search/gas-stations/by-address"

# Database column -> E-Control station id
STATIONS = {
    "avanti": 1354797,          # Avanti St. Pölten, Wiener Straße 92
    "jet": 1354952,             # Jet St. Pölten
    "jet_langenrohr": 1354956,  # Jet Langenrohr
    "bp": 35664,                # BP Böheimkirchen
}

# The E-Control API has no lookup by station id. A by-address search returns the
# 10 nearest stations, but only the 5 cheapest of them (more on ties) come with a
# price. So the query points are chosen so that each station ranks as high as
# possible among its neighbours. Every price in every response is used, so one
# query can cover several stations.
PROBES = [
    ("Avanti St. Pölten", 48.2067799743733, 15.64137878463607),
    ("Jet St. Pölten", 48.18980282362078, 15.61827453516601),
    ("Jet St. Pölten, 3.7 km west", 48.18980282362078, 15.56827453516601),
    ("Jet Langenrohr", 48.3186840860446, 16.0212912048759),
    # Right at BP the cheap stations of St. Pölten are among the 10 nearest
    ("BP Böheimkirchen, 3.7 km east", 48.19106866623074, 15.816024098126344),
]

# Only queried if the station still has no price after PROBES
FALLBACK_PROBES = {
    "jet": [
        ("Jet St. Pölten, 3.7 km east", 48.18980282362078, 15.66827453516601),
    ],
    "jet_langenrohr": [
        ("Jet Langenrohr, 5.5 km north", 48.3686840860446, 16.0212912048759),
    ],
    "bp": [
        ("BP Böheimkirchen, 5.5 km north", 48.24106866623074, 15.766024098126344),
        ("BP Böheimkirchen, 5.5 km south", 48.14106866623074, 15.766024098126344),
        ("BP Böheimkirchen", 48.19106866623074, 15.766024098126344),
    ],
}

REQUEST_TIMEOUT = 10
REQUEST_DELAY = 2


def write_fuel_prices(timestamp, jet, avanti, jet_langenrohr, bp):
    host, _, port = DATABASE_URL.partition(":")
    connection = None
    logging.info("Writing row for %s", timestamp)
    try:
        connection = psycopg2.connect(user=DATABASE_USERNAME,
                                      password=DATABASE_PASSWORD,
                                      host=host,
                                      port=port or "5432",
                                      database="fuelprices",
                                      connect_timeout=10)
        cursor = connection.cursor()
        insert_query = """insert into fuelprices (timestamp, jet, avanti, jet_langenrohr, bp) values (%s, %s, %s, %s, %s)"""
        insert_values = (timestamp, jet, avanti, jet_langenrohr, bp)
        cursor.execute(insert_query, insert_values)
        logging.info("Inserted: (%s, %s, %s, %s, %s)" % insert_values)
        connection.commit()
    except psycopg2.errors.UniqueViolation:
        # Happens for the repeated local times when daylight saving time ends
        logging.warning("A row for %s already exists, skipped", timestamp)
    except Exception as error:
        logging.error("Error while writing to PostgreSQL: %s", error)
    finally:
        if connection:
            connection.close()


def search(latitude, longitude):
    """Returns the stations near the given point, retries once on errors."""
    params = dict(latitude=latitude, longitude=longitude, fuelType="SUP", includeClosed="true")
    for attempt in (1, 2):
        try:
            res = requests.get(url=API_URL, params=params, timeout=REQUEST_TIMEOUT)
            res.raise_for_status()
            return res.json()
        except (requests.RequestException, ValueError) as error:
            if attempt == 2:
                raise
            logging.warning("Request failed (%s), retrying", error)
            time.sleep(REQUEST_DELAY)


def probe(label, latitude, longitude, prices):
    """Queries one point and adds every returned price to prices (station id -> amount)."""
    try:
        stations = search(latitude, longitude)
    except Exception as error:
        logging.error("Probe %s failed: %s", label, error)
        return

    priced = []
    for station in stations:
        amount = next((p["amount"] for p in station.get("prices", []) if p.get("fuelType") == "SUP"), None)
        if amount is not None:
            priced.append(amount)
            prices.setdefault(station["id"], amount)

    # Rank of each target in this response and how much more expensive it may get
    # before it drops out of the priced ones (it is then the most expensive)
    found = []
    for column, station_id in STATIONS.items():
        station = next((s for s in stations if s["id"] == station_id), None)
        if station is None:
            continue
        amount = next((p["amount"] for p in station.get("prices", []) if p.get("fuelType") == "SUP"), None)
        if amount is None:
            found.append("%s not in top %d" % (column, len(priced)))
        else:
            rank = sorted(priced).index(amount) + 1
            found.append("%s %.3f (#%d/%d, %.1f ct headroom)" % (column, amount, rank, len(priced), (max(priced) - amount) * 100))
    logging.info("Probe %s: %s", label, ", ".join(found) or "no targets")


def fuel_prices():
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S+02")

    prices = {}
    for i, (label, latitude, longitude) in enumerate(PROBES):
        if i:
            time.sleep(REQUEST_DELAY)
        probe(label, latitude, longitude, prices)

    for column, fallbacks in FALLBACK_PROBES.items():
        for label, latitude, longitude in fallbacks:
            if STATIONS[column] in prices:
                break
            time.sleep(REQUEST_DELAY)
            probe(label, latitude, longitude, prices)

    result = {column: prices.get(station_id) for column, station_id in STATIONS.items()}
    missing = [column for column, amount in result.items() if amount is None]
    if missing:
        logging.warning("No price for: %s", ", ".join(missing))

    if len(missing) < len(result):
        write_fuel_prices(timestamp, result["jet"], result["avanti"], result["jet_langenrohr"], result["bp"])


def seconds_until_next_run(now=None):
    """Seconds until the next :00:10 or :30:10 (10 s after the full/half hour)."""
    now = now or datetime.now()
    slot = now.replace(minute=0 if now.minute < 30 else 30, second=10, microsecond=0)
    if slot <= now:
        slot += timedelta(minutes=30)
    return (slot - now).total_seconds()


if __name__ == "__main__":
    if not DATABASE_URL:
        sys.exit("DATABASE_URL is not set")

    if "--once" in sys.argv or os.getenv("RUN_ONCE") == "1":
        fuel_prices()
        sys.exit(0)

    logging.info("Starting collector, collecting at :00 and :30")
    while True:
        time.sleep(seconds_until_next_run())
        try:
            fuel_prices()
        except Exception:
            logging.exception("Collecting fuel prices failed")
