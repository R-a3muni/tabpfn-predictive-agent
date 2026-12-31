"""Restricted implementation of https://docs.priorlabs.ai/api/rest-quickstart.

Only the selected HTTPS destinations are allowed. No redirects or fallback.
"""
import csv
import http.client
import io
import json
import math
import os
import re
import ssl
import sys
import time
from urllib.parse import urlsplit

API = "api.priorlabs.ai"
STORE = "p2or-datasets-prod.storage.googleapis.com"
ESTIMATORS = 4
GOOGLE = "generativelanguage.googleapis.com"
GEMINI = "/v1beta/models/gemini-4-hydrogen:generateContent"
CALLS = {"estimate_cost", "prepare_train_set_upload", "fit", "get_fit_status",
         "prepare_test_set_upload", "predict", "get_predict_result"}


def send(host, method, path, body, headers):
    approved = ((host == API and ((method == "GET" and path == "/tabpfn/get_settings")
                                  or (method == "POST" and path in {"/tabpfn/" + r for r in CALLS})))
                or (host == STORE and method == "PUT" and path.startswith("/") and "?" in path)
                or (host == GOOGLE and method == "POST" and path == GEMINI))
    if not approved:
        raise ValueError("Outbound route refused")
    conn = http.client.HTTPSConnection(host, port=443, context=ssl.create_default_context(), timeout=120)
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        if resp.status == 429 and host == API:
            wait = resp.getheader("Retry-After")
            seconds = wait if isinstance(wait, str) and re.fullmatch("[0-9]{1,8}", wait) else "unknown"
            stage = path.rsplit("/", 1)[-1]
            raise RuntimeError(f"{host} HTTP 429 at {stage}. Stopped without fallback. "
                               f"Retry seconds {seconds}. Check request limits and daily or monthly "
                               "token allowance before trying again. A quote does not reserve tokens.")
        if not 200 <= resp.status < 300:
            raise RuntimeError(f"{host} HTTP {resp.status}. Stopped without fallback.")
        raw = resp.read(8_000_001)
        if len(raw) > 8_000_000:
            raise RuntimeError("Response too large")
        return raw
    except (OSError, http.client.HTTPException) as exc:
        raise RuntimeError(f"{host} connection failed ({type(exc).__name__})") from None
    finally:
        conn.close()


def api(route, **params):
    key = os.environ.get("TABPFN_TOKEN", "").strip()
    if not re.fullmatch(r"[a-zA-Z0-9._-]+", key):
        raise ValueError("Set TABPFN_TOKEN locally to use live mode")
    get = route == "get_settings"
    raw = send(API, "GET" if get else "POST", "/tabpfn/" + route,
               None if get else json.dumps(params).encode(),
               {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        answer = json.loads(raw)
    except (ValueError, RecursionError):
        raise RuntimeError(f"Invalid TabPFN {route} response") from None
    if not isinstance(answer, dict) or answer.get("error_code") or answer.get("status") == "failed":
        raise RuntimeError(f"TabPFN {route} failed")
    return answer


def _destination(info):
    urls = info.get("signed_urls") if isinstance(info, dict) else None
    if (not isinstance(urls, list) or len(urls) != 1 or not isinstance(urls[0], str)
            or not urls[0].isascii() or re.search(r"[\x00-\x20\x7f]", urls[0])):
        raise ValueError("Expected a single CSV upload destination")
    try:
        url = urlsplit(urls[0])
    except ValueError:
        raise ValueError("Invalid upload destination") from None
    headers = info.get("required_headers")
    if (url.scheme != "https" or url.netloc != STORE or not url.query or url.fragment
            or not url.path.startswith("/") or url.path.startswith("//")
            or not isinstance(headers, dict)
            or any(k.lower() not in {"content-type", "x-goog-content-length-range", "host"}
                   or not isinstance(v, str) or not v.isascii() or not v.isprintable()
                   or (k.lower() == "host" and v != STORE) for k, v in headers.items())):
        raise ValueError("Unexpected upload destination or headers")
    return url.path + "?" + url.query, headers


def put(info, payload):
    path, headers = _destination(info)
    send(STORE, "PUT", path, payload, headers)


def _finite(value):
    return type(value) in (float, int) and abs(value) <= sys.float_info.max


def _identifier(reply, key):
    value = reply.get(key)
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError("Missing or invalid TabPFN job ID")
    return value


def poll(answer, route, key):
    until = time.monotonic() + 300
    job = answer.get(key)
    while answer.get("status") == "pending":
        if _identifier(answer, key) != job:
            raise RuntimeError("Invalid TabPFN job ID")
        wait = answer.get("retry_in_secs")
        if wait is not None and (not _finite(wait) or wait < 0):
            raise RuntimeError("Invalid TabPFN retry interval")
        # A server-requested delay cannot be shortened to fit our local deadline.
        delay = max(1, wait or 2)
        if time.monotonic() + delay >= until:
            raise TimeoutError("TabPFN timed out")
        time.sleep(delay)
        if time.monotonic() >= until:
            raise TimeoutError("TabPFN timed out")
        answer = api(route, **{key: job})
    if answer.get("status", "completed") != "completed":
        raise RuntimeError("Unexpected TabPFN job status")
    if answer.get(key, job) != job:
        raise RuntimeError("Changed TabPFN job ID")
    return answer


def cost(n, width, m, *, upload_bytes=None):
    if any(type(size) is not int or size < 1 for size in (n, width, m)):
        raise ValueError("Invalid regression dimensions")
    settings = api("get_settings")
    models = settings.get("model_limits")
    limits = models.get("v4") if isinstance(models, dict) else None
    checks = {"train_set_max_rows": n, "test_set_max_rows": m, "max_cols": width,
              "train_set_max_cells": n*width, "train_set_max_upload_cells": n*width,
              "test_set_max_cells": m*width, "predict_row_pairs_budget": n*m}
    if not isinstance(limits, dict) or any(type(limits.get(k)) is not int for k in checks):
        raise ValueError("Missing or invalid TabPFN-4 limits")
    if any(v > limits[k] for k, v in checks.items()):
        raise ValueError("Table exceeds current TabPFN-4 limits")
    byte_limit = settings.get("dataset_max_size_bytes")
    if upload_bytes is not None and (type(byte_limit) is not int or upload_bytes > byte_limit):
        raise ValueError("Cannot confirm dataset size within current TabPFN-4 limits")
    quote = api("estimate_cost", operation="predict", model_version="v4", train_rows=n,
                raw_columns=width, n_estimators=ESTIMATORS, test_rows=m).get("estimated_cost")
    if not _finite(quote) or not 0 <= quote <= 50000:
        raise ValueError("Cannot confirm quote within this demo's 50,000 token ceiling")
    return quote


def train_regression(x, y):
    fmt = {"format": "csv"}
    training = api("prepare_train_set_upload", x_train_info=fmt, y_train_info=fmt)
    # Validate both destinations before sending any training data.
    train_id = _identifier(training, "train_set_upload_id")
    x_url, x_headers = _destination(training.get("x_train_info"))
    y_url, y_headers = _destination(training.get("y_train_info"))
    send(STORE, "PUT", x_url, x, x_headers)
    send(STORE, "PUT", y_url, y, y_headers)
    fit = poll(api("fit", train_set_upload_id=train_id,
                   task_config={"task": "regression", "tabpfn_config": {
                       "model_path": "v4_default", "n_estimators": ESTIMATORS}}),
               "get_fit_status", "fitted_train_set_id")
    return _identifier(fit, "fitted_train_set_id")


def predict_regression(ref, test):
    fmt = {"format": "csv"}
    query = api("prepare_test_set_upload", fitted_train_set_id=ref, x_test_info=fmt)
    test_id = _identifier(query, "test_set_upload_id")
    put(query.get("x_test_info"), test)
    answer = poll(api("predict", fitted_train_set_id=ref, test_set_upload_id=test_id,
                      task_config={"task": "regression", "predict_params": {"output_type": "mean"}}),
                  "get_predict_result", "fitted_test_set_id")
    meta = answer.get("metadata")
    if not isinstance(meta, dict) or meta.get("billing_model_version") != "v4":
        raise RuntimeError("Unconfirmed TabPFN-4 response")
    if meta.get("n_estimators", ESTIMATORS) != ESTIMATORS or meta.get("execution_mode", "standard") != "standard":
        raise RuntimeError("TabPFN settings differ from the quoted prediction")
    values = answer.get("prediction")
    if not isinstance(values, list) or not values or not all(_finite(value) for value in values):
        raise ValueError("Invalid regression reply")
    public = {k: meta[k] for k in ("billing_model_version", "n_estimators", "execution_mode") if k in meta}
    return values, public


def _numeric_csv(data, count, width):
    """Verify the actual numeric upload against the dimensions sent for pricing."""
    if type(data) is not bytes:
        raise ValueError("Expected CSV bytes")
    try:
        rows = csv.reader(io.StringIO(data.decode("ascii"), newline=""), strict=True)
        names = next(rows, [])
        if len(names) != width or len(set(names)) != width or not all(names):
            raise ValueError
        seen = 0
        for row in rows:
            if len(row) != width or not all(math.isfinite(float(x)) for x in row):
                raise ValueError
            seen += 1
        if seen != count:
            raise ValueError
    except (csv.Error, ValueError):
        raise ValueError("Invalid numeric CSV or incorrect dimensions") from None
    return names


def regress(x, y, test, n, width, m):
    features = _numeric_csv(x, n, width)
    target = _numeric_csv(y, n, 1)
    if _numeric_csv(test, m, width) != features or target[0] in features:
        raise ValueError("Regression features differ or include the target")
    # Treat training features and targets together as one upload for the byte cap.
    quote = cost(n, width, m, upload_bytes=max(len(x) + len(y), len(test)))
    ref = train_regression(x, y)
    output, public = predict_regression(ref, test)
    if len(output) != m:
        raise ValueError("Invalid regression reply length")
    return output, public, quote

