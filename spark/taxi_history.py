"""Reduce every yellow-taxi trip since 2011 to one small table that Text2BI can turn into a dashboard."""

import argparse
import json
import time

from pyspark.sql import SparkSession, functions as F

COLUMNS = {
    "tpep_pickup_datetime": "timestamp", "tpep_dropoff_datetime": "timestamp", "PULocationID": "int",
    "payment_type": "int", "trip_distance": "double", "fare_amount": "double", "tip_amount": "double",
}
MEASURES = ("Trips", "Card trips", "Earnings", "Hours with passengers", "Miles")


def read_trips(spark, folder):
    """Files from different years store the same column with different types, so read each one and align them.

    The month comes from the file name, because some meters had a wrong clock.
    """
    path = spark.sparkContext._jvm.org.apache.hadoop.fs.Path(f"{folder.rstrip('/')}/*/yellow_tripdata_*.parquet")
    found = path.getFileSystem(spark.sparkContext._jsc.hadoopConfiguration()).globStatus(path)
    parts = None
    for file in sorted(item.getPath().toString() for item in found):
        month = spark.read.parquet(file).select(
            *(F.col(name).cast(kind).alias(name) for name, kind in COLUMNS.items()),
            F.to_date(F.lit(file[-15:-8] + "-01")).alias("month"))
        parts = month if parts is None else parts.unionByName(month)
    return parts


def area(borough, zone, service):
    """Airports and the busy part of Manhattan work so differently that they stand on their own."""
    return (F.when(zone.isin("JFK Airport", "LaGuardia Airport"), zone)
            .when((borough == "Manhattan") & (service == "Yellow Zone"), "Manhattan core")
            .when(borough == "Manhattan", "Upper Manhattan")
            .when(borough.isin("Bronx", "Brooklyn", "Queens"), borough)
            .otherwise("Other"))  # unknown places, and places with almost no yellow-taxi pickups


def summarize(trips, zones):
    pickup = F.col("tpep_pickup_datetime")
    hours = (F.col("tpep_dropoff_datetime").cast("double") - pickup.cast("double")) / 3600
    start = F.floor(F.hour(pickup) / 3) * 3
    usable = (
        (F.trunc(pickup, "month") == F.col("month")) & hours.between(1 / 60, 3)
        & F.col("fare_amount").between(0.01, 500) & F.col("tip_amount").between(0, 500)
        & F.col("trip_distance").between(0.01, 100)
    )
    # Add up first and look up the area of each zone after, so the big table never has to be joined.
    groups = trips.where(usable).groupBy(
        "month", F.col("PULocationID").alias("zone"), start.alias("start"),
        F.dayofweek(pickup).isin(1, 7).alias("weekend")).agg(
        F.count("*").alias("Trips"), F.sum((F.col("payment_type") == 1).cast("int")).alias("Card trips"),
        F.sum(F.col("fare_amount") + F.col("tip_amount")).alias("Earnings"),
        F.sum(hours).alias("Hours with passengers"), F.sum("trip_distance").alias("Miles"))
    return (groups.join(F.broadcast(zones), "zone", "left")
            .groupBy(F.year("month").alias("Year"), F.date_format("month", "MM MMM").alias("Month"),
                     F.coalesce("area", F.lit("Other")).alias("Area"),
                     F.when(F.col("weekend"), "Weekend").otherwise("Weekday").alias("Day"),
                     F.format_string("%02d-%02d h", "start", F.col("start") + 3).alias("Time of day"))
            .agg(*(F.round(F.sum(name)).cast("long").alias(name) for name in MEASURES))
            .orderBy("Year", "Month", "Area", "Day", "Time of day"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, help="Folder with one folder per year")
    parser.add_argument("--zones", required=True, help="The official taxi_zone_lookup.csv")
    parser.add_argument("--output", required=True, help="New folder for the CSV file")
    args, _ = parser.parse_known_args()
    # The files hold New York clock times without a zone. UTC has no clock changes, so trip lengths stay right.
    spark = SparkSession.builder.appName("text2bi-taxi-history").config("spark.sql.session.timeZone", "UTC").getOrCreate()
    spark.sparkContext.setLogLevel("ERROR")
    zones = spark.read.csv(args.zones, header=True).select(
        F.col("LocationID").cast("int").alias("zone"), area(F.col("Borough"), F.col("Zone"), F.col("service_zone")).alias("area"))
    trips = read_trips(spark, args.input)
    start = time.perf_counter()
    table = summarize(trips, zones).cache()
    rows = table.count()
    seconds = round(time.perf_counter() - start, 1)
    table.coalesce(1).write.csv(args.output, header=True, mode="overwrite")
    kept, money = table.agg(F.sum("Trips"), F.sum("Earnings")).first()
    print("RESULT " + json.dumps({"trips": trips.count(), "kept": kept, "earnings": money, "rows": rows, "seconds": seconds}), flush=True)
    spark.stop()


if __name__ == "__main__":
    main()
