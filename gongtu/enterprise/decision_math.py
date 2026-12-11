"""Deterministic calculations shared by the decision endpoints and workflow."""

from decimal import Decimal, InvalidOperation
from statistics import mean, median, stdev
from urllib.parse import quote, urlencode

DECISION_VERSION = "0.7.0"


def number(value):
    try:
        result = Decimal(str(value))
    except (TypeError, ValueError, InvalidOperation):
        return None
    return result if result.is_finite() and abs(result) < 10**18 else None


def scalar(value):
    return float(value) if value is not None else None


def distribution(values):
    return {
        "count": len(values), "mean": scalar(mean(values)) if values else None,
        "median": scalar(median(values)) if values else None,
        "min": scalar(min(values)) if values else None, "max": scalar(max(values)) if values else None,
        "sample_stddev": scalar(stdev(values)) if len(values) > 1 else None,
    }


def rate(numerator, denominator, unknown=0):
    return {"numerator": numerator, "denominator": denominator, "unknown": unknown,
            "ratio": numerator / denominator if denominator else None}


def correlation(pairs):
    """Descriptive Pearson association, including point-biserial for binary outcomes."""
    count = len(pairs)
    if count < 3:
        return {"n": count, "pearson_r": None, "state": "insufficient_pairs"}
    xs, ys = zip(*pairs, strict=True)
    mx, my = mean(xs), mean(ys)
    a = sum((x - mx) ** 2 for x in xs)
    b = sum((y - my) ** 2 for y in ys)
    if not a or not b:
        return {"n": count, "pearson_r": None, "state": "constant_series"}
    covariance = sum((x - mx) * (y - my) for x, y in pairs)
    return {"n": count, "pearson_r": scalar(covariance / (a*b).sqrt()), "state": "descriptive"}


def individuals_chart(values):
    """Retrospective I chart and successive ranges. Gaps break moving ranges."""
    observed = [value for value in values if value is not None]
    ranges = [abs(a - b) if a is not None and b is not None else None for a, b in zip(values, values[1:])]
    usable = [value for value in ranges if value is not None]
    if len(observed) < 5 or len(usable) < 4 or mean(usable) == 0:
        return {"status": "insufficient_variation_or_pairs", "n": len(observed), "pairs": len(usable)}
    center = mean(observed)
    mr = mean(usable)
    sigma = mr / Decimal("1.128")
    lower, upper = center - 3 * sigma, center + 3 * sigma
    mr_upper = Decimal("3.267") * mr
    individuals_signals = [i for i, v in enumerate(values) if v is not None and not lower <= v <= upper]
    range_signals = [i for i, v in enumerate(ranges, 1) if v is not None and v > mr_upper]
    return {"status": "exploratory", "n": len(observed), "pairs": len(usable), "center": scalar(center),
            "lower": scalar(lower), "upper": scalar(upper), "within_sigma": scalar(sigma),
            "mr_center": scalar(mr), "mr_lower": 0.0, "mr_upper": scalar(mr_upper),
            "moving_ranges": [None, *(scalar(v) for v in ranges)],
            "outside_i": individuals_signals, "outside_mr": range_signals}


def source_ref(row):
    ident = row["source_record_id"]
    return {"source": row["source"], "resource": row["resource"], "id": ident, "time": row["event_time"],
            "dataset_revision": row["dataset_revision"],
            "url": f"/api/platform/source-original/{row['source']}/{quote(ident, safe='')}?" +
                   urlencode({"resource": row["resource"]})}
