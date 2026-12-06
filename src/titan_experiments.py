#!/usr/bin/env python3
"""
titan_experiments.py
====================
Experiment harness for Amazon Nova (Micro, Lite) and Amazon Titan Text G1
(Lite, Express) on Amazon Bedrock.

Experiments: prompt variations, temperature, max tokens, data types,
Micro vs. Lite, and a four-model side-by-side comparison.

Prerequisites
-------------
1. IAM permissions: see iam/harness-policy.json (least privilege).
2. boto3 >= 1.34, aws-xray-sdk, cryptography  (pip install -r src/requirements.txt)
3. Bedrock model access enabled in the target region (default us-west-2).

Usage
-----
    python3 src/titan_experiments.py --kms-key-id <key-arn>
    python3 src/titan_experiments.py --exp model_comparison --kms-key-id <key-arn>
    python3 src/titan_experiments.py --secret-id nova-harness/config --debug

Lambda entry point: ``titan_experiments.lambda_handler`` (see template.yaml).
"""

import argparse
import base64
import csv
import io
import json
import logging
import os
import sys
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Iterator

import boto3
from botocore.exceptions import ClientError

try:  # X-Ray is optional at import time so the module stays usable without it.
    from aws_xray_sdk.core import patch as _xray_patch
    from aws_xray_sdk.core import xray_recorder

    _HAS_XRAY = True
except ImportError:  # pragma: no cover - exercised only when the SDK is absent
    _HAS_XRAY = False

# ─────────────────────────────────────────────────────────────────────────────
# CONFIGURATION
# ─────────────────────────────────────────────────────────────────────────────

# Region is parameterized: --region flag > HARNESS_REGION env var > us-west-2.
REGION = os.environ.get("HARNESS_REGION", "us-west-2")

MODELS = {
    "micro":         "us.amazon.nova-micro-v1:0",   # cross-region inference profile (required in us-west-2)
    "lite":          "amazon.nova-lite-v1:0",
    "titan_lite":    "amazon.titan-text-lite-v1",
    "titan_express": "amazon.titan-text-express-v1",
}

# Models known to be end-of-life on Bedrock (as of late 2025/2026).
# invoke() logs one quiet warning and skips them instead of calling the API.
KNOWN_EOL_MODELS: set[str] = {"titan_lite", "titan_express"}

# Models that must use the legacy invoke_model API instead of Converse.
# Empty by default: Titan Text G1 supports Converse. A model listed here is
# called through invoke_model directly. Independently, invoke() falls back to
# invoke_model automatically if Converse rejects a model as unsupported.
LEGACY_INVOKE_MODELS: set[str] = set()

# ── PRICING (APPROXIMATE, USD per 1,000 tokens, on-demand) ───────────────────
# Estimates for cost comparison only. Verify and update against
# https://aws.amazon.com/bedrock/pricing/ before relying on them.
# Every key in MODELS must have an entry in both dicts (enforced by tests).
PRICE_PER_1K_INPUT_TOKENS = {
    "micro":         0.000035,
    "lite":          0.000060,
    "titan_lite":    0.000300,
    "titan_express": 0.000800,
}
PRICE_PER_1K_OUTPUT_TOKENS = {
    "micro":         0.000140,
    "lite":          0.000240,
    "titan_lite":    0.000400,
    "titan_express": 0.001600,
}

# Experiments 1, 2, 3 and 4 run on this model
DEFAULT_MODEL = "lite"

# ── Experiment 1: Prompt variations ──────────────────────────────────────────
PROMPT_VARIATIONS = [
    {"label": "vague", "prompt": "Tell me about climate."},
    {
        "label": "detailed",
        "prompt": (
            "In exactly three bullet points, explain the primary causes of "
            "climate change, focusing on human activities since 1950."
        ),
    },
    {
        "label": "with_format_instruction",
        "prompt": (
            "Explain climate change. Format your answer as:\n"
            "CAUSE: <one sentence>\nEFFECT: <one sentence>\nSOLUTION: <one sentence>"
        ),
    },
    {"label": "zero_shot", "prompt": "Summarize the greenhouse effect in two sentences."},
    {
        "label": "few_shot",
        "prompt": (
            "Summarize a scientific concept in two sentences.\n\n"
            "Concept: Photosynthesis\n"
            "Summary: Plants convert sunlight, water, and CO2 into glucose and oxygen. "
            "This process is the foundation of most food chains on Earth.\n\n"
            "Concept: The greenhouse effect\n"
            "Summary:"
        ),
    },
]
PROMPT_VARIATION_CONFIG = {"temperature": 0.7, "top_p": 0.9, "max_tokens": 200}

# ── Experiment 2: Temperature ─────────────────────────────────────────────────
TEMPERATURE_PROMPT = (
    "Write a one-sentence creative tagline for a coffee shop called 'Morning Fog'."
)
TEMPERATURE_VALUES = [0.1, 0.3, 0.7, 1.0]   # Nova accepts (0, 1]; 0.0 is invalid
TEMPERATURE_SAMPLES_PER_VALUE = 3
TEMPERATURE_CONFIG = {"top_p": 0.9, "max_tokens": 80}

# ── Experiment 3: max tokens ──────────────────────────────────────────────────
MAX_TOKEN_PROMPT = (
    "Explain the history of the internet from its origins in the 1960s "
    "through to modern cloud computing."
)
MAX_TOKEN_VALUES = [10, 30, 80, 200, 500]
MAX_TOKEN_CONFIG = {"temperature": 0.5, "top_p": 0.9}

# ── Experiment 4: Data types ──────────────────────────────────────────────────
DATA_TYPE_INPUTS = [
    {
        "label": "plain_prose",
        "task": "Summarize in one sentence:",
        "input": (
            "The Amazon rainforest, often referred to as the 'lungs of the Earth', "
            "produces about 20% of the world's oxygen and is home to 10% of all "
            "species on the planet. Deforestation threatens this critical ecosystem."
        ),
    },
    {
        "label": "json",
        "task": "Extract the customer name and total order value from this JSON:",
        "input": json.dumps({
            "order_id": "ORD-9921",
            "customer": {"name": "Alice Nguyen", "tier": "gold"},
            "items": [
                {"sku": "A1", "qty": 2, "unit_price": 14.99},
                {"sku": "B7", "qty": 1, "unit_price": 39.00},
            ],
            "shipping": 5.99,
        }, indent=2),
    },
    {
        "label": "csv",
        "task": "Which product had the highest revenue? Answer in one sentence.",
        "input": (
            "product,units_sold,unit_price\n"
            "Widget A,120,9.99\n"
            "Widget B,45,24.99\n"
            "Widget C,300,4.49\n"
            "Widget D,80,14.99\n"
        ),
    },
    {
        "label": "code",
        "task": "Explain what this Python function does in plain English:",
        "input": (
            "def fib(n, memo={}):\n"
            "    if n in memo: return memo[n]\n"
            "    if n <= 1: return n\n"
            "    memo[n] = fib(n-1, memo) + fib(n-2, memo)\n"
            "    return memo[n]"
        ),
    },
    {
        "label": "text_table",
        "task": "Which city has the highest population density? Answer in one sentence.",
        "input": (
            "City         | Population | Area (km²)\n"
            "-------------|------------|----------\n"
            "New York     | 8,336,817  | 783\n"
            "Los Angeles  | 3,979,576  | 1,302\n"
            "Chicago      | 2,693,976  | 606\n"
            "Houston      | 2,304,580  | 1,777\n"
        ),
    },
    {
        "label": "non_english",
        "task": "Translate the following Spanish text to English:",
        "input": (
            "La inteligencia artificial está transformando la manera en que "
            "las empresas operan y toman decisiones estratégicas."
        ),
    },
]
DATA_TYPE_CONFIG = {"temperature": 0.3, "top_p": 0.9, "max_tokens": 200}

# ── Experiment 5: model comparison ────────────────────────────────────────────
COMPARISON_PROMPTS = [
    "Write a haiku about machine learning.",
    (
        "A customer emailed: 'My order #4521 hasn't arrived after 3 weeks. "
        "I'm very frustrated.' Write a professional, empathetic reply."
    ),
    (
        "Given: all mammals are warm-blooded; whales are mammals. "
        "What can we conclude about whales? Explain your reasoning."
    ),
    (
        "Write a Python function that takes a list of integers and returns "
        "the two numbers that sum closest to zero."
    ),
]
COMPARISON_CONFIG = {"temperature": 0.5, "top_p": 0.9, "max_tokens": 300}
MICRO_LITE_KEYS = ("micro", "lite")
COMPARISON_MODEL_KEYS = ("micro", "lite", "titan_lite", "titan_express")
COMPARISON_COLUMNS = [
    "prompt", "model", "latency_ms", "input_tokens", "output_tokens",
    "completion_reason", "approx_cost_usd", "output_preview",
]

# ── Output files / encryption ────────────────────────────────────────────────
RESULTS_JSON = "nova_results.json"
RESULTS_CSV  = "nova_results.csv"
ENCRYPTED_SUFFIX = ".enc"
RESULTS_S3_PREFIX = "results"
KMS_ENCRYPTION_CONTEXT = {"purpose": "nova-harness-results"}

CSV_FIELDS = [
    "experiment", "model_key", "model_id", "label",
    "temperature", "top_p", "max_tokens",
    "input_tokens", "output_tokens", "total_tokens",
    "latency_ms", "completion_reason",
    "approx_cost_usd", "output_text",
]

# ─────────────────────────────────────────────────────────────────────────────
# STRUCTURED LOGGING (JSON, CloudWatch-friendly)
# ─────────────────────────────────────────────────────────────────────────────

logger = logging.getLogger("titan_experiments")

# Correlates every log line of one CLI run / Lambda invocation.
request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

_RESERVED_LOG_ATTRS = set(
    logging.LogRecord("x", 0, "x", 0, "x", (), None).__dict__
) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    """Formats each record as one JSON object per line.

    Base fields: timestamp, level, logger, message, request_id (and trace_id
    when running under X-Ray). Anything passed via ``extra={...}`` is merged in
    as top-level fields (model_id, latency_ms, input_tokens, ...).
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        trace_id = os.environ.get("_X_AMZN_TRACE_ID")
        if trace_id:
            payload["trace_id"] = trace_id
        for key, value in record.__dict__.items():
            if key not in _RESERVED_LOG_ATTRS and not key.startswith("_"):
                payload.setdefault(key, value)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(debug: bool = False) -> None:
    """Route this module's logs to stdout (CloudWatch in Lambda) as JSON.

    ``debug`` controls the level: DEBUG when true, otherwise INFO.
    """
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    logger.propagate = False  # avoid duplicate lines with Lambda's root handler


# ─────────────────────────────────────────────────────────────────────────────
# X-RAY TRACING (no-op when the SDK is missing or disabled)
# ─────────────────────────────────────────────────────────────────────────────

_XRAY_ENABLED = _HAS_XRAY and os.environ.get("AWS_XRAY_SDK_ENABLED", "true").lower() != "false"
if _XRAY_ENABLED:
    xray_recorder.configure(context_missing="LOG_ERROR")
    _xray_patch(("botocore",))  # every boto3 call becomes a subsegment


def _annotate(segment: Any, **annotations: Any) -> None:
    """Best-effort X-Ray annotations; tracing must never break the workload."""
    if segment is None:
        return
    for key, value in annotations.items():
        try:
            segment.put_annotation(key, value)
        except Exception:  # noqa: BLE001 - tracing failures are non-fatal
            logger.debug("xray_annotation_failed", extra={"annotation": key})


@contextmanager
def _trace(name: str, *, root: bool = False, **annotations: Any) -> Iterator[Any]:
    """Open an X-Ray (sub)segment. ``root=True`` for CLI use (no Lambda segment)."""
    if not _XRAY_ENABLED:
        yield None
        return
    manager = xray_recorder.in_segment(name) if root else xray_recorder.in_subsegment(name)
    with manager as segment:
        _annotate(segment, **annotations)
        yield segment


# ─────────────────────────────────────────────────────────────────────────────
# CORE INFRASTRUCTURE
# ─────────────────────────────────────────────────────────────────────────────

ALL_RECORDS: list[dict[str, Any]] = []
DEBUG = False  # kept for compatibility; log level is set by configure_logging()


class ConfigError(Exception):
    """Missing or invalid runtime configuration (secrets, KMS key, bucket)."""


class ResponseParseError(Exception):
    """Bedrock returned a response shape this harness does not understand."""


_CLIENTS: dict[tuple[str, str], Any] = {}


def get_client(service: str) -> Any:
    """Cached boto3 client. Bedrock uses REGION; other services use the
    caller's own region (Lambda's region, or the profile's), falling back to REGION."""
    if service == "bedrock-runtime":
        region = REGION
    else:
        region = (os.environ.get("AWS_REGION")
                  or boto3.session.Session().region_name
                  or REGION)
    key = (service, region)
    if key not in _CLIENTS:
        _CLIENTS[key] = boto3.client(service, region_name=region)
    return _CLIENTS[key]


def _error_info(exc: ClientError) -> tuple[str, str, str | None]:
    err = exc.response.get("Error", {})
    return (
        err.get("Code", "Unknown"),
        err.get("Message", ""),
        exc.response.get("ResponseMetadata", {}).get("RequestId"),
    )


def _estimate_cost(model_key: str, input_tokens: int, output_tokens: int) -> float:
    return (
        input_tokens / 1000 * PRICE_PER_1K_INPUT_TOKENS[model_key]
        + output_tokens / 1000 * PRICE_PER_1K_OUTPUT_TOKENS[model_key]
    )


_LEGACY_STOP_REASONS = {"FINISH": "end_turn", "LENGTH": "max_tokens"}


def _call_converse(model_id: str, prompt: str, inference_config: dict[str, Any]) -> dict[str, Any]:
    """Converse API call, normalized to a common result shape."""
    resp = get_client("bedrock-runtime").converse(
        modelId=model_id,
        messages=[{"role": "user", "content": [{"text": prompt}]}],
        inferenceConfig=inference_config,
    )
    try:
        text = resp["output"]["message"]["content"][0].get("text", "").strip()
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ResponseParseError(json.dumps(resp, default=str)[:300]) from exc
    usage = resp.get("usage", {})
    return {
        "text": text,
        "input_tokens": int(usage.get("inputTokens", 0)),
        "output_tokens": int(usage.get("outputTokens", 0)),
        "stop_reason": resp.get("stopReason", "UNKNOWN"),
        "request_id": resp.get("ResponseMetadata", {}).get("RequestId"),
        "api": "converse",
    }


def _call_invoke_model(model_id: str, prompt: str, inference_config: dict[str, Any]) -> dict[str, Any]:
    """Legacy invoke_model call using the Titan Text request/response schema."""
    body = {
        "inputText": prompt,
        "textGenerationConfig": {
            "maxTokenCount": inference_config["maxTokens"],
            "temperature": inference_config["temperature"],
            "topP": inference_config["topP"],
            "stopSequences": inference_config.get("stopSequences", []),
        },
    }
    resp = get_client("bedrock-runtime").invoke_model(
        modelId=model_id,
        body=json.dumps(body),
        contentType="application/json",
        accept="application/json",
    )
    raw = resp["body"].read()
    try:
        payload = json.loads(raw)
        result = payload["results"][0]
        text = result.get("outputText", "").strip()
        reason = str(result.get("completionReason", "UNKNOWN"))
        return {
            "text": text,
            "input_tokens": int(payload.get("inputTextTokenCount", 0)),
            "output_tokens": int(result.get("tokenCount", 0)),
            "stop_reason": _LEGACY_STOP_REASONS.get(reason, reason.lower()),
            "request_id": resp.get("ResponseMetadata", {}).get("RequestId"),
            "api": "invoke_model",
        }
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise ResponseParseError(str(raw)[:300]) from exc


def _converse_unsupported(exc: ClientError) -> bool:
    """True when Bedrock says this model cannot be called through Converse."""
    code, msg, _ = _error_info(exc)
    lowered = msg.lower()
    return code == "ValidationException" and "converse" in lowered and (
        "support" in lowered or "not available" in lowered
    )


def invoke(
    model_key: str,
    prompt: str,
    temperature: float = 0.7,
    top_p: float = 0.9,
    max_tokens: int = 300,
    stop_sequences: list[str] | None = None,
    experiment: str = "",
    label: str = "",
) -> dict[str, Any] | None:
    """Calls Bedrock via Converse (maxTokens / topP naming), falling back to
    legacy invoke_model for models that require it. Returns the record, or
    None if the call failed (the failure is logged)."""
    model_id = MODELS[model_key]

    # Quiet skip for known end-of-life models (avoids noisy ResourceNotFoundException logs).
    if model_key in KNOWN_EOL_MODELS:
        logger.warning("model_end_of_life_skipped", extra={
            "model_key": model_key, "model_id": model_id,
            "experiment": experiment, "label": label,
            "reason": "This model version has reached the end of its life on Amazon Bedrock.",
        })
        return None

    inference_config: dict[str, Any] = {
        "temperature": float(min(max(temperature, 0.1), 1.0)),
        "topP":        float(top_p),
        "maxTokens":   int(max_tokens),
    }
    if stop_sequences:
        inference_config["stopSequences"] = stop_sequences

    base = {"model_id": model_id, "model_key": model_key,
            "experiment": experiment, "label": label}
    logger.debug("bedrock_request", extra={**base, "inference_config": inference_config,
                                           "prompt_chars": len(prompt)})

    max_retries = 3
    use_legacy = model_key in LEGACY_INVOKE_MODELS
    result: dict[str, Any] | None = None
    latency_ms = 0

    with _trace("bedrock_invoke", model_id=model_id, model_key=model_key,
                experiment=experiment) as segment:
        for attempt in range(1, max_retries + 1):
            t0 = time.monotonic()
            try:
                if use_legacy:
                    result = _call_invoke_model(model_id, prompt, inference_config)
                else:
                    try:
                        result = _call_converse(model_id, prompt, inference_config)
                    except ClientError as exc:
                        if not _converse_unsupported(exc):
                            raise
                        logger.warning("converse_unsupported_fallback", extra=base)
                        use_legacy = True
                        result = _call_invoke_model(model_id, prompt, inference_config)
                latency_ms = round((time.monotonic() - t0) * 1000)
                break

            except ClientError as e:
                code, msg, req_id = _error_info(e)
                err = {**base, "error_code": code, "error_message": msg,
                       "bedrock_request_id": req_id, "attempt": attempt}
                _annotate(segment, error_code=code)

                if code == "ThrottlingException":
                    wait = 2 ** (attempt - 1)
                    logger.warning("bedrock_throttled", extra={
                        **err, "max_retries": max_retries,
                        "wait_s": wait if attempt < max_retries else 0})
                    if attempt < max_retries:
                        time.sleep(wait)
                    continue
                if code == "AccessDeniedException":
                    logger.error("bedrock_access_denied", extra={
                        **err, "hint": f"Ensure bedrock:InvokeModel is allowed for {model_id}"})
                    return None
                if code == "ValidationException":
                    logger.error("bedrock_validation_error", extra=err)
                    return None
                logger.error("bedrock_client_error", extra=err)
                return None

            except ResponseParseError as exc:
                logger.error("bedrock_parse_error", extra={
                    **base, "response_excerpt": str(exc), "attempt": attempt})
                _annotate(segment, error_code="ResponseParseError")
                return None

        if result is None:
            logger.error("bedrock_retries_exhausted", extra={**base, "max_retries": max_retries})
            return None

        input_tokens, output_tokens = result["input_tokens"], result["output_tokens"]
        cost = _estimate_cost(model_key, input_tokens, output_tokens)
        _annotate(segment, stop_reason=result["stop_reason"], api=result["api"],
                  latency_ms=latency_ms)

    record: dict[str, Any] = {
        "experiment":         experiment,
        "model_key":          model_key,
        "model_id":           model_id,
        "label":              label,
        "temperature":        temperature,
        "top_p":              top_p,
        "max_tokens":         max_tokens,
        "input_tokens":       input_tokens,
        "output_tokens":      output_tokens,
        "total_tokens":       input_tokens + output_tokens,
        "latency_ms":         latency_ms,
        "completion_reason":  result["stop_reason"],
        "approx_cost_usd":    round(cost, 8),
        "output_text":        result["text"],
        "api":                result["api"],
        "bedrock_request_id": result["request_id"],
        "timestamp":          datetime.now(timezone.utc).isoformat(),
    }
    ALL_RECORDS.append(record)
    logger.info("bedrock_invoke_success", extra={
        **base,
        "api": result["api"],
        "latency_ms": latency_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "completion_reason": result["stop_reason"],
        "approx_cost_usd": record["approx_cost_usd"],
        "bedrock_request_id": result["request_id"],
    })
    return record


# ── Table helper (structured: one log record per row) ─────────────────────────

def log_table(title: str, columns: list[str], rows: list[list[Any]]) -> None:
    """Emit a result table as structured log records, one per row."""
    for index, row in enumerate(rows):
        logger.info("table_row", extra={
            "table": title, "row_index": index, "row": dict(zip(columns, row))})
    logger.info("table_complete", extra={"table": title, "row_count": len(rows)})


def _preview(text: str, width: int) -> str:
    return text[:width].replace("\n", " ")


def _step_failed(experiment: str, label: str) -> None:
    logger.warning("experiment_step_failed", extra={"experiment": experiment, "label": label})


# ── Output serialization / encryption / persistence ───────────────────────────

def _records_to_json_bytes(records: list[dict[str, Any]]) -> bytes:
    return json.dumps(records, indent=2).encode("utf-8")


def _records_to_csv_bytes(records: list[dict[str, Any]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(records)
    return buffer.getvalue().encode("utf-8")


def encrypt_bytes(data: bytes, kms_key_id: str) -> bytes:
    """Envelope-encrypt ``data`` (AES-256-GCM) with a KMS data key.

    Returns a JSON envelope (bytes) holding the KMS-encrypted data key, nonce
    and ciphertext. Reverse with :func:`decrypt_bytes` (requires kms:Decrypt).
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    data_key = get_client("kms").generate_data_key(
        KeyId=kms_key_id, KeySpec="AES_256", EncryptionContext=KMS_ENCRYPTION_CONTEXT)
    nonce = os.urandom(12)
    aad = json.dumps(KMS_ENCRYPTION_CONTEXT, sort_keys=True).encode()
    ciphertext = AESGCM(data_key["Plaintext"]).encrypt(nonce, data, aad)
    envelope = {
        "version": 1,
        "algorithm": "AES-256-GCM",
        "kms_key_id": data_key.get("KeyId", kms_key_id),
        "encrypted_data_key": base64.b64encode(data_key["CiphertextBlob"]).decode(),
        "nonce": base64.b64encode(nonce).decode(),
        "ciphertext": base64.b64encode(ciphertext).decode(),
    }
    return json.dumps(envelope).encode("utf-8")


def decrypt_bytes(blob: bytes) -> bytes:
    """Decrypt an envelope produced by :func:`encrypt_bytes`."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    envelope = json.loads(blob)
    plaintext_key = get_client("kms").decrypt(
        CiphertextBlob=base64.b64decode(envelope["encrypted_data_key"]),
        EncryptionContext=KMS_ENCRYPTION_CONTEXT,
    )["Plaintext"]
    aad = json.dumps(KMS_ENCRYPTION_CONTEXT, sort_keys=True).encode()
    return AESGCM(plaintext_key).decrypt(
        base64.b64decode(envelope["nonce"]),
        base64.b64decode(envelope["ciphertext"]),
        aad,
    )


def decrypt_file(path: str) -> bytes:
    """Read and decrypt a local ``*.enc`` results file."""
    with open(path, "rb") as f:
        return decrypt_bytes(f.read())


def _write_private(path: str, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def build_s3_key(request_id: str) -> str:
    return f"{RESULTS_S3_PREFIX}/{request_id}/{RESULTS_JSON}"


def upload_results_to_s3(body: bytes, bucket: str, key: str, kms_key_id: str) -> str:
    """Upload with SSE-KMS (explicit key). Returns the s3:// URI."""
    get_client("s3").put_object(
        Bucket=bucket,
        Key=key,
        Body=body,
        ContentType="application/json",
        ServerSideEncryption="aws:kms",
        SSEKMSKeyId=kms_key_id,
        BucketKeyEnabled=True,
    )
    uri = f"s3://{bucket}/{key}"
    logger.info("results_uploaded", extra={
        "s3_uri": uri, "bytes": len(body), "kms_key_id": kms_key_id})
    return uri


def save_results(
    kms_key_id: str | None = None,
    s3_bucket: str | None = None,
    encrypt: bool = True,
) -> list[str]:
    """Write results locally (KMS-encrypted by default) and optionally to S3.

    Local files are ``nova_results.json.enc`` / ``nova_results.csv.enc``.
    Raises ConfigError if encryption (or S3) is requested without a KMS key.
    Returns the list of local paths written.
    """
    if (encrypt or s3_bucket) and not kms_key_id:
        raise ConfigError("A KMS key is required to encrypt results (--kms-key-id or secret).")

    json_bytes = _records_to_json_bytes(ALL_RECORDS)
    csv_bytes = _records_to_csv_bytes(ALL_RECORDS)

    if encrypt:
        targets = [
            (RESULTS_JSON + ENCRYPTED_SUFFIX, encrypt_bytes(json_bytes, kms_key_id)),
            (RESULTS_CSV + ENCRYPTED_SUFFIX, encrypt_bytes(csv_bytes, kms_key_id)),
        ]
    else:
        logger.warning("plaintext_results_write", extra={
            "reason": "--no-encrypt was set; results are NOT encrypted at rest"})
        targets = [(RESULTS_JSON, json_bytes), (RESULTS_CSV, csv_bytes)]

    for path, data in targets:
        _write_private(path, data)

    s3_uri = None
    if s3_bucket:
        s3_uri = upload_results_to_s3(
            json_bytes, s3_bucket, build_s3_key(request_id_var.get()), kms_key_id)

    paths = [p for p, _ in targets]
    logger.info("results_saved", extra={
        "files": paths, "record_count": len(ALL_RECORDS),
        "encrypted": encrypt, "s3_uri": s3_uri})
    return paths


# ── Secrets Manager ──────────────────────────────────────────────────────────

def load_secret_config(secret_id: str) -> dict[str, Any]:
    """Fetch runtime configuration from Secrets Manager (JSON SecretString).

    Expected keys: ``results_bucket`` and ``kms_key_arn``. Secret values are
    never logged, only the key names.
    """
    try:
        resp = get_client("secretsmanager").get_secret_value(SecretId=secret_id)
    except ClientError as exc:
        code, _, req_id = _error_info(exc)
        logger.error("secret_fetch_failed", extra={
            "secret_id": secret_id, "error_code": code, "aws_request_id": req_id})
        raise ConfigError(f"Could not read secret {secret_id!r}: {code}") from exc

    raw = resp.get("SecretString")
    if not raw:
        raise ConfigError(f"Secret {secret_id!r} has no SecretString (binary secrets unsupported).")
    try:
        config = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Secret {secret_id!r} is not valid JSON.") from exc
    if not isinstance(config, dict):
        raise ConfigError(f"Secret {secret_id!r} must be a JSON object.")
    logger.info("secret_loaded", extra={"secret_id": secret_id, "keys": sorted(config)})
    return config


# ─────────────────────────────────────────────────────────────────────────────
# EXPERIMENT 1: Prompt variations
# ─────────────────────────────────────────────────────────────────────────────

def experiment_prompt_variations() -> None:
    logger.info("experiment_start", extra={
        "experiment": "prompt_variations", "model_key": DEFAULT_MODEL})

    cfg = PROMPT_VARIATION_CONFIG
    rows = []

    for pv in PROMPT_VARIATIONS:
        rec = invoke(
            model_key=DEFAULT_MODEL,
            prompt=pv["prompt"],
            temperature=cfg["temperature"],
            top_p=cfg["top_p"],
            max_tokens=cfg["max_tokens"],
            experiment="prompt_variations",
            label=pv["label"],
        )
        if rec:
            rows.append([
                pv["label"], rec["output_tokens"], rec["completion_reason"],
                _preview(rec["output_text"], 120),
            ])
        else:
            _step_failed("prompt_variations", pv["label"])

    log_table(
        "Prompt Variations - Summary",
        ["Label", "Out Tokens", "Reason", "Output Preview (120 chars)"],
        rows,
    )

    for pv in PROMPT_VARIATIONS:
        matching = [r for r in ALL_RECORDS
                    if r["experiment"] == "prompt_variations" and r["label"] == pv["label"]]
        if matching:
            logger.info("full_output", extra={
                "experiment": "prompt_variations", "label": pv["label"],
                "prompt": pv["prompt"][:100], "output_text": matching[-1]["output_text"]})


# ─────────────────────────────────────────────────────────────────────────────
# EXPERIMENT 2: Temperature
# ─────────────────────────────────────────────────────────────────────────────

def _lexical_overlap(texts: list[str]) -> float:
    if len(texts) < 2:
        return 1.0
    word_sets = [set(t.lower().split()) for t in texts]
    pairs, total = 0, 0.0
    for i in range(len(word_sets)):
        for j in range(i + 1, len(word_sets)):
            a, b = word_sets[i], word_sets[j]
            union = a | b
            total += len(a & b) / len(union) if union else 1.0
            pairs += 1
    return round(total / pairs, 3) if pairs else 1.0


def experiment_temperature() -> None:
    logger.info("experiment_start", extra={"experiment": "temperature"})

    cfg = TEMPERATURE_CONFIG
    rows = []

    for temp in TEMPERATURE_VALUES:
        samples: list[str] = []
        for s in range(TEMPERATURE_SAMPLES_PER_VALUE):
            label = f"temp_{temp}_s{s}"
            rec = invoke(
                model_key=DEFAULT_MODEL,
                prompt=TEMPERATURE_PROMPT,
                temperature=temp,
                top_p=cfg["top_p"],
                max_tokens=cfg["max_tokens"],
                experiment="temperature",
                label=label,
            )
            if rec:
                samples.append(rec["output_text"])
            else:
                _step_failed("temperature", label)

        if samples:
            rows.append([
                temp,
                len(samples),
                len(set(samples)),
                _lexical_overlap(samples),
                _preview(samples[0], 100),
            ])

    log_table(
        "Temperature - Variability Summary",
        ["Temp", "Samples", "Distinct", "Avg Jaccard Overlap", "Sample 0 Preview"],
        rows,
    )


# ─────────────────────────────────────────────────────────────────────────────
# EXPERIMENT 3: max tokens
# ─────────────────────────────────────────────────────────────────────────────

def experiment_max_tokens() -> None:
    logger.info("experiment_start", extra={"experiment": "max_tokens"})

    cfg = MAX_TOKEN_CONFIG
    rows = []

    for max_tok in MAX_TOKEN_VALUES:
        rec = invoke(
            model_key=DEFAULT_MODEL,
            prompt=MAX_TOKEN_PROMPT,
            temperature=cfg["temperature"],
            top_p=cfg["top_p"],
            max_tokens=max_tok,
            experiment="max_tokens",
            label=f"max_{max_tok}",
        )
        if rec:
            truncated = rec["completion_reason"] == "max_tokens"
            rows.append([
                max_tok, rec["output_tokens"], rec["completion_reason"],
                "YES" if truncated else "no",
                _preview(rec["output_text"], 100),
            ])
        else:
            _step_failed("max_tokens", f"max_{max_tok}")

    log_table(
        "maxTokens - Truncation Summary",
        ["Limit", "Actual Out Tokens", "Reason", "Truncated?", "Output Preview"],
        rows,
    )


# ─────────────────────────────────────────────────────────────────────────────
# EXPERIMENT 4: Data types
# ─────────────────────────────────────────────────────────────────────────────

def experiment_data_types() -> None:
    logger.info("experiment_start", extra={
        "experiment": "data_types", "model_key": DEFAULT_MODEL})

    cfg = DATA_TYPE_CONFIG
    rows = []

    for item in DATA_TYPE_INPUTS:
        label = item["label"]
        rec = invoke(
            model_key=DEFAULT_MODEL,
            prompt=f"{item['task']}\n\n{item['input']}",
            temperature=cfg["temperature"],
            top_p=cfg["top_p"],
            max_tokens=cfg["max_tokens"],
            experiment="data_types",
            label=label,
        )
        if rec:
            rows.append([
                label, item["task"][:40], rec["output_tokens"],
                rec["completion_reason"], _preview(rec["output_text"], 120),
            ])
        else:
            _step_failed("data_types", label)

    log_table(
        "Data Types - Results",
        ["Label", "Task (40 chars)", "Out Tokens", "Reason", "Output Preview"],
        rows,
    )

    for item in DATA_TYPE_INPUTS:
        matching = [r for r in ALL_RECORDS
                    if r["experiment"] == "data_types" and r["label"] == item["label"]]
        if matching:
            logger.info("full_output", extra={
                "experiment": "data_types", "label": item["label"],
                "task": item["task"], "output_text": matching[-1]["output_text"]})


# ─────────────────────────────────────────────────────────────────────────────
# EXPERIMENT 5: model comparison (pure logic first, then the runners)
# ─────────────────────────────────────────────────────────────────────────────

def _prompt_label(record: dict[str, Any]) -> str:
    """'titan_lite_prompt_0' (model_key 'titan_lite') -> 'prompt_0'."""
    label = record.get("label", "")
    prefix = f"{record.get('model_key', '')}_"
    return label[len(prefix):] if label.startswith(prefix) else label


def build_comparison_rows(
    records: list[dict[str, Any]], preview_chars: int = 80
) -> list[dict[str, Any]]:
    """Side-by-side rows: one per (prompt, model), ordered by prompt then by
    the order of MODELS. Reports latency, tokens, completion reason, estimated
    cost and an output preview."""
    order = {key: i for i, key in enumerate(MODELS)}
    rows = [
        {
            "prompt": _prompt_label(r),
            "model": r["model_key"],
            "latency_ms": r["latency_ms"],
            "input_tokens": r["input_tokens"],
            "output_tokens": r["output_tokens"],
            "completion_reason": r["completion_reason"],
            "approx_cost_usd": r["approx_cost_usd"],
            "output_preview": _preview(r["output_text"], preview_chars),
        }
        for r in records
    ]
    rows.sort(key=lambda row: (row["prompt"], order.get(row["model"], len(order))))
    return rows


def summarize_models(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per-model aggregates over comparison records (MODELS order)."""
    summary = []
    for model_key in MODELS:
        recs = [r for r in records if r["model_key"] == model_key]
        if not recs:
            continue
        n = len(recs)
        summary.append({
            "model_key": model_key,
            "model_id": MODELS[model_key],
            "calls": n,
            "avg_latency_ms": round(sum(r["latency_ms"] for r in recs) / n),
            "avg_input_tokens": round(sum(r["input_tokens"] for r in recs) / n, 1),
            "avg_output_tokens": round(sum(r["output_tokens"] for r in recs) / n, 1),
            "total_cost_usd": round(sum(r["approx_cost_usd"] for r in recs), 8),
            "truncated_calls": sum(1 for r in recs if r["completion_reason"] == "max_tokens"),
        })
    return summary


def find_missing_results(
    records: list[dict[str, Any]], model_keys: tuple[str, ...], prompt_count: int
) -> list[str]:
    """Labels expected in a comparison but absent (e.g. a model that failed)."""
    expected = {f"{m}_prompt_{i}" for m in model_keys for i in range(prompt_count)}
    return sorted(expected - {r["label"] for r in records})


def _run_comparison(model_keys: tuple[str, ...], experiment: str, title: str) -> None:
    cfg = COMPARISON_CONFIG
    logger.info("experiment_start", extra={
        "experiment": experiment, "models": [MODELS[m] for m in model_keys]})

    for i, prompt in enumerate(COMPARISON_PROMPTS):
        label = f"prompt_{i}"
        for model_key in model_keys:
            rec = invoke(
                model_key=model_key,
                prompt=prompt,
                temperature=cfg["temperature"],
                top_p=cfg["top_p"],
                max_tokens=cfg["max_tokens"],
                experiment=experiment,
                label=f"{model_key}_{label}",
            )
            if not rec:
                _step_failed(experiment, f"{model_key}_{label}")

    records = [r for r in ALL_RECORDS if r["experiment"] == experiment]
    rows = build_comparison_rows(records)
    log_table(title, COMPARISON_COLUMNS, [[row[c] for c in COMPARISON_COLUMNS] for row in rows])

    missing = find_missing_results(records, model_keys, len(COMPARISON_PROMPTS))
    if missing:
        logger.warning("comparison_incomplete", extra={"experiment": experiment, "missing": missing})
    for stats in summarize_models(records):
        logger.info("aggregate_stats", extra={"experiment": experiment, **stats})


def experiment_micro_vs_lite() -> None:
    _run_comparison(MICRO_LITE_KEYS, "micro_vs_lite", "Micro vs. Lite - Side-by-Side")


def experiment_model_comparison() -> None:
    _run_comparison(COMPARISON_MODEL_KEYS, "model_comparison",
                    "Nova Micro / Nova Lite / Titan Lite / Titan Express - Side-by-Side")


# ─────────────────────────────────────────────────────────────────────────────
# ENTRY POINTS
# ─────────────────────────────────────────────────────────────────────────────

EXPERIMENT_MAP = {
    "prompt_variations": experiment_prompt_variations,
    "temperature":       experiment_temperature,
    "max_tokens":        experiment_max_tokens,
    "data_types":        experiment_data_types,
    "micro_vs_lite":     experiment_micro_vs_lite,
    "model_comparison":  experiment_model_comparison,
}


def run_experiments(names: list[str]) -> list[dict[str, Any]]:
    """Run the named experiments from a clean slate and return the records."""
    ALL_RECORDS.clear()  # Lambda containers are reused; never leak records across runs
    for name in names:
        with _trace(f"experiment_{name}", experiment=name):
            EXPERIMENT_MAP[name]()
    return ALL_RECORDS


def _main_inner(args: argparse.Namespace) -> int:
    config: dict[str, Any] = load_secret_config(args.secret_id) if args.secret_id else {}
    kms_key_id = args.kms_key_id or config.get("kms_key_arn")
    s3_bucket = args.s3_bucket or config.get("results_bucket")
    encrypt = not args.no_encrypt

    # Fail fast, before spending money on Bedrock calls.
    if (encrypt or s3_bucket) and not kms_key_id:
        raise ConfigError(
            "No KMS key configured. Pass --kms-key-id, provide kms_key_arn via "
            "--secret-id, or use --no-encrypt for local development.")

    to_run = list(EXPERIMENT_MAP) if args.exp == "all" else [args.exp]
    logger.info("run_started", extra={
        "region": REGION, "models": list(MODELS.values()), "experiments": to_run,
        "encrypt": encrypt, "s3_bucket": s3_bucket})

    run_experiments(to_run)
    save_results(kms_key_id=kms_key_id, s3_bucket=s3_bucket, encrypt=encrypt)
    logger.info("run_complete", extra={"record_count": len(ALL_RECORDS)})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Nova / Titan Bedrock experiment harness")
    parser.add_argument(
        "--exp", choices=list(EXPERIMENT_MAP) + ["all"], default="all",
        help="Which experiment to run (default: all)")
    parser.add_argument("--debug", action="store_true",
                        help="DEBUG log level (logs request configuration)")
    parser.add_argument("--region", default=None,
                        help=f"AWS region for Bedrock (default: {REGION})")
    parser.add_argument("--secret-id", default=os.environ.get("HARNESS_SECRET_ID"),
                        help="Secrets Manager secret with results_bucket / kms_key_arn")
    parser.add_argument("--kms-key-id", default=None,
                        help="KMS key ARN/alias used to encrypt result files and S3 uploads")
    parser.add_argument("--s3-bucket", default=None,
                        help="Also upload JSON results to this S3 bucket (SSE-KMS)")
    parser.add_argument("--no-encrypt", action="store_true",
                        help="Write plaintext local files (local development only)")
    return parser


def main(argv: list[str] | None = None) -> int:
    global DEBUG, REGION
    args = build_parser().parse_args(argv)
    DEBUG = args.debug
    if args.region:
        REGION = args.region
    configure_logging(args.debug)

    token = request_id_var.set(str(uuid.uuid4()))
    try:
        with _trace("titan_experiments.main", root=True, region=REGION):
            return _main_inner(args)
    except ConfigError as exc:
        logger.error("configuration_error", extra={"error_message": str(exc)})
        return 2
    finally:
        request_id_var.reset(token)


def lambda_handler(event: dict[str, Any] | None, context: Any) -> dict[str, Any]:
    """Run one experiment (or all) and upload JSON results to S3 (SSE-KMS).

    Event: ``{"experiment": "all" | <name>, "debug": false}``. Bucket and KMS
    key come from the Secrets Manager secret named by HARNESS_SECRET_ID.
    """
    event = event or {}
    request_id = getattr(context, "aws_request_id", None) or str(uuid.uuid4())
    token = request_id_var.set(request_id)
    configure_logging(bool(event.get("debug")))
    try:
        with _trace("lambda_handler"):
            experiment = event.get("experiment", "all")
            if experiment != "all" and experiment not in EXPERIMENT_MAP:
                logger.error("invalid_experiment", extra={"experiment": experiment})
                return {"statusCode": 400, "body": {
                    "request_id": request_id,
                    "error": f"Unknown experiment {experiment!r}",
                    "valid": list(EXPERIMENT_MAP) + ["all"]}}

            try:
                secret_id = os.environ.get("HARNESS_SECRET_ID")
                if not secret_id:
                    raise ConfigError("HARNESS_SECRET_ID is not set.")
                config = load_secret_config(secret_id)
                bucket, key_arn = config.get("results_bucket"), config.get("kms_key_arn")
                if not bucket or not key_arn:
                    raise ConfigError("Secret must contain results_bucket and kms_key_arn.")
            except ConfigError as exc:
                logger.error("configuration_error", extra={"error_message": str(exc)})
                return {"statusCode": 500, "body": {
                    "request_id": request_id, "error": "Configuration error"}}

            names = list(EXPERIMENT_MAP) if experiment == "all" else [experiment]
            logger.info("run_started", extra={
                "region": REGION, "models": list(MODELS.values()), "experiments": names})
            records = run_experiments(names)
            uri = upload_results_to_s3(
                _records_to_json_bytes(records), bucket, build_s3_key(request_id), key_arn)
            logger.info("run_complete", extra={"record_count": len(records), "s3_uri": uri})
            return {"statusCode": 200, "body": {
                "request_id": request_id, "region": REGION, "experiments": names,
                "record_count": len(records), "s3_uri": uri}}
    finally:
        request_id_var.reset(token)


if __name__ == "__main__":
    sys.exit(main())
