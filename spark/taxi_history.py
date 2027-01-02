"""Reduce every yellow-taxi trip since 2011 to one small table that Text2BI can turn into a dashboard."""

import argparse
import json
import time

from pyspark.sql import SparkSession, functions as F

COLUMNS = {
    "tpep_pickup_datetime": "timestamp", "PULocationID": "int", "payment_type": "int",
    "trip_distance": "double", "tip_amount": "double", "total_amount": "double",
}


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


def summarize(trips, zones):
    hour = F.hour("tpep_pickup_datetime")
    time_of_day = (F.when(hour < 6, "Night (0-6)").when(hour < 12, "Morning (6-12)")
                   .when(hour < 18, "Afternoon (12-18)").otherwise("Evening (18-24)"))
    payment = F.when(F.col("payment_type") == 1, "Card").when(F.col("payment_type") == 2, "Cash").otherwise("Other")
    usable = (
        (F.trunc("tpep_pickup_datetime", "month") == F.col("month"))
        & F.col("total_amount").between(0.01, 1000) & F.col("trip_distance").between(0.01, 100)
        & F.col("tip_amount").between(0, 1000)
    )
    # Add up first and look up the borough of each zone after, so the big table never has to be joined.
    groups = trips.where(usable).groupBy(
        "month", F.col("PULocationID").alias("zone"), time_of_day.alias("time_of_day"), payment.alias("payment")).agg(
        F.count("*").alias("trips"), F.sum("total_amount").alias("revenue"),
        F.sum("tip_amount").alias("tips"), F.sum("trip_distance").alias("miles"))
    return (groups.join(F.broadcast(zones), "zone", "left")
            .groupBy("month", F.coalesce("borough", F.lit("Unknown")).alias("borough"), "time_of_day", "payment")
            .agg(*(F.sum(name).alias(name) for name in ("trips", "revenue", "tips", "miles")))
            .select(F.col("month").alias("Month"), F.col("borough").alias("Borough"), F.col("time_of_day").alias("Time of day"),
                    F.col("payment").alias("Payment"), F.col("trips").alias("Trips"), F.round("revenue").cast("long").alias("Revenue"),
                    F.round("tips").cast("long").alias("Tips"), F.round("miles").cast("long").alias("Miles"))
            .orderBy("Month", "Borough", "Time of day", "Payment"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, help="Folder with one folder per year")
    parser.add_argument("--zones", required=True, help="The official taxi_zone_lookup.csv")
    parser.add_argument("--output", required=True, help="New folder for the CSV file")
    args, _ = parser.parse_known_args()
    spark = SparkSession.builder.appName("text2bi-taxi-history").getOrCreate()
    spark.sparkContext.setLogLevel("ERROR")
    zones = (spark.read.csv(args.zones, header=True)
             .select(F.col("LocationID").cast("int").alias("zone"),
                     F.when(F.col("Borough").isin("Unknown", "N/A"), "Unknown").otherwise(F.col("Borough")).alias("borough")))
    trips = read_trips(spark, args.input)
    start = time.perf_counter()
    table = summarize(trips, zones).cache()
    rows = table.count()
    seconds = round(time.perf_counter() - start, 1)
    table.coalesce(1).write.csv(args.output, header=True, mode="overwrite")
    kept, money = table.agg(F.sum("Trips"), F.sum("Revenue")).first()
    print("RESULT " + json.dumps({"trips": trips.count(), "kept": kept, "revenue": money, "rows": rows, "seconds": seconds}), flush=True)
    spark.stop()


if __name__ == "__main__":
    main()
