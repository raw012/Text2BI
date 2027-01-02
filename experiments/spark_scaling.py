"""How much faster is Spark with more machines? Times one job on growing data and prints a JSON line for each."""

import argparse
import json
import statistics
import time

from pyspark.sql import SparkSession, functions as F


def years(text):
    first, _, last = text.partition("-")
    return range(int(first), int(last or first) + 1)


def trips(spark, folder, chosen):
    """Files from different years store the same column with different number types, so read each one and align them."""
    parts = None
    hadoop = spark.sparkContext._jvm.org.apache.hadoop.fs.Path
    for year in chosen:
        root = hadoop(f"{folder.rstrip('/')}/{year}")
        found = root.getFileSystem(spark.sparkContext._jsc.hadoopConfiguration()).globStatus(hadoop(root, "*.parquet"))
        for path in sorted(item.getPath().toString() for item in found):
            month = spark.read.parquet(path).select(
                F.to_date("tpep_pickup_datetime").alias("day"),
                F.col("PULocationID").cast("int").alias("zone"),
                F.col("total_amount").cast("double").alias("total"))
            parts = month if parts is None else parts.unionByName(month)
    return parts


def work(frame):
    """Group by day and zone, which makes the machines exchange data, then reduce to figures that can be compared."""
    groups = frame.where("zone is not null").groupBy("day", "zone").agg(
        F.count("*").alias("trips"), F.sum("total").alias("money"), F.percentile_approx("total", 0.95, 100).alias("high"))
    row = groups.agg(F.sum("trips"), F.sum("money"), F.count("*"), F.avg("high")).first()
    return {"trips": row[0], "money": round(row[1]), "groups": row[2]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--sizes", default="2024,2019-2024,2011-2024")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--machines", type=int, required=True, help="Working machines to wait for")
    args, _ = parser.parse_known_args()
    spark = SparkSession.builder.appName("text2bi-scaling").getOrCreate()
    context = spark.sparkContext
    context.setLogLevel("ERROR")
    deadline = time.time() + 180
    while (ready := context._jsc.sc().getExecutorMemoryStatus().size() - 1) < args.machines and time.time() < deadline:
        time.sleep(2)
    if ready != args.machines:
        raise SystemExit(f"Wanted {args.machines} machines, got {ready}.")
    for number, size in enumerate(args.sizes.split(",")):
        frame = trips(spark, args.input, years(size))
        if number == 0:
            work(frame)  # warm up, not counted
        times = []
        for _ in range(args.repeats):
            start = time.perf_counter()
            result = work(frame)
            times.append(round(time.perf_counter() - start, 2))
        print("RESULT " + json.dumps({"machines": ready, "years": size,
                                      "seconds": statistics.median(times), "all": times, **result}), flush=True)
    spark.stop()


if __name__ == "__main__":
    main()
