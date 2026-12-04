#!/usr/bin/env python3
"""
titan_experiments.py
===================
Experiment harness for Amazon Nova Micro and Nova Lite (Bedrock Converse API).
Experiments: prompt variations, temperature, max tokens, data types, Micro vs. Lite.

Prerequisites
-------------
1. IAM permission: bedrock:InvokeModel on both model ARNs.
2. boto3 >= 1.34  (pip install --upgrade boto3)

Usage
-----
    python3 titan_experiments.py                 # all experiments
    python3 titan_experiments.py --exp temperature
    python3 titan_experiments.py --debug         # print request bodies
"""

import argparse
import csv
import json
import time
from datetime import datetime, timezone
from typing import Any

import boto3
from botocore.exceptions import ClientError

# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# CONFIGURATION
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

REGION = "us-east-1"

MODELS = {
    "micro": "amazon.nova-micro-v1:0",
    "lite":  "amazon.nova-lite-v1:0",
}

PRICE_PER_1K_INPUT_TOKENS  = {"micro": 0.000035, "lite": 0.000060}
PRICE_PER_1K_OUTPUT_TOKENS = {"micro": 0.000140, "lite": 0.000240}

# Experiments 1, 2, 3 and 4 run on this model
DEFAULT_MODEL = "lite"

# â”€â”€ Experiment 1: Prompt variations â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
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

# â”€â”€ Experiment 2: Temperature â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
TEMPERATURE_PROMPT = (
    "Write a one-sentence creative tagline for a coffee shop called 'Morning Fog'."
)
TEMPERATURE_VALUES = [0.1, 0.3, 0.7, 1.0]   # Nova accepts (0, 1]; 0.0 is invalid
TEMPERATURE_SAMPLES_PER_VALUE = 3
TEMPERATURE_CONFIG = {"top_p": 0.9, "max_tokens": 80}

# â”€â”€ Experiment 3: max tokens â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
MAX_TOKEN_PROMPT = (
    "Explain the history of the internet from its origins in the 1960s "
    "through to modern cloud computing."
)
MAX_TOKEN_VALUES = [10, 30, 80, 200, 500]
MAX_TOKEN_CONFIG = {"temperature": 0.5, "top_p": 0.9}

# â”€â”€ Experiment 4: Data types â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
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
            "City         | Population | Area (kmÂ²)\n"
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
            "La inteligencia artificial estÃ¡ transformando la manera en que "
            "las empresas operan y toman decisiones estratÃ©gicas."
        ),
    },
]
DATA_TYPE_CONFIG = {"temperature": 0.3, "top_p": 0.9, "max_tokens": 200}

# â”€â”€ Experiment 5: Micro vs. Lite â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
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

# â”€â”€ Output files â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
RESULTS_JSON = "nova_results.json"
RESULTS_CSV  = "nova_results.csv"

# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# CORE INFRASTRUCTURE
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

# Uses the AWS_PROFILE set in ~/.zshrc
client = boto3.client("bedrock-runtime", region_name=REGION)

ALL_RECORDS: list[dict[str, Any]] = []
DEBUG = False

CSV_FIELDS = [
    "experiment", "model_key", "model_id", "label",
    "temperature", "top_p", "max_tokens",
    "input_tokens", "output_tokens", "total_tokens",
    "latency_ms", "completion_reason",
    "approx_cost_usd", "output_text",
]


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
    """Calls the Bedrock Converse API (maxTokens / topP naming, no schemaVersion)."""
    model_id = MODELS[model_key]

    inference_config: dict[str, Any] = {
        "temperature": float(min(max(temperature, 0.1), 1.0)),
        "topP":        float(top_p),
        "maxTokens":   int(max_tokens),
    }
    if stop_sequences:
        inference_config["stopSequences"] = stop_sequences

    messages = [{"role": "user", "content": [{"text": prompt}]}]

    if DEBUG:
        print(f"\n    [debug] {model_id} inferenceConfig: {json.dumps(inference_config)}")

    max_retries = 3
    resp: dict[str, Any] | None = None

    for attempt in range(max_retries):
        try:
            t0 = time.monotonic()
            resp = client.converse(
                modelId=model_id,
                messages=messages,
                inferenceConfig=inference_config,
            )
            latency_ms = round((time.monotonic() - t0) * 1000)
            break

        except ClientError as e:
            code = e.response["Error"]["Code"]
            msg  = e.response["Error"]["Message"]

            if code == "ThrottlingException":
                wait = 2 ** attempt
                print(f"    [throttle] {model_key} attempt {attempt+1}/{max_retries} "
                      f"- waiting {wait}s ...")
                time.sleep(wait)
                continue
            if code == "AccessDeniedException":
                print(f"    [ACCESS DENIED] {model_key}: {msg}")
                print(f"    -> Ensure bedrock:InvokeModel is allowed for {model_id}")
                return None
            if code == "ValidationException":
                print(f"    [VALIDATION ERROR] {model_key}/{label}: {msg}")
                return None
            print(f"    [ERROR] {code}: {msg}")
            return None

    if resp is None:
        print(f"    [ERROR] Giving up on {model_key}/{label} after {max_retries} throttled attempts")
        return None

    try:
        output_text = resp["output"]["message"]["content"][0].get("text", "").strip()
    except (KeyError, IndexError, TypeError):
        print(f"    [PARSE ERROR] Unexpected response shape: {json.dumps(resp, default=str)[:300]}")
        return None

    usage             = resp.get("usage", {})
    input_tokens      = int(usage.get("inputTokens", 0))
    output_tokens     = int(usage.get("outputTokens", 0))
    completion_reason = resp.get("stopReason", "UNKNOWN")

    cost = (
        input_tokens  / 1000 * PRICE_PER_1K_INPUT_TOKENS[model_key]
        + output_tokens / 1000 * PRICE_PER_1K_OUTPUT_TOKENS[model_key]
    )

    record: dict[str, Any] = {
        "experiment":        experiment,
        "model_key":         model_key,
        "model_id":          model_id,
        "label":             label,
        "temperature":       temperature,
        "top_p":             top_p,
        "max_tokens":        max_tokens,
        "input_tokens":      input_tokens,
        "output_tokens":     output_tokens,
        "total_tokens":      input_tokens + output_tokens,
        "latency_ms":        latency_ms,
        "completion_reason": completion_reason,
        "approx_cost_usd":   round(cost, 8),
        "output_text":       output_text,
        "timestamp":         datetime.now(timezone.utc).isoformat(),
    }
    ALL_RECORDS.append(record)
    return record


# â”€â”€ Table helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _col(text: Any, width: int) -> str:
    return str(text)[:width].ljust(width)


def _divider(widths: list[int]) -> str:
    return "+" + "+".join("-" * (w + 2) for w in widths) + "+"


def _row(values: list[Any], widths: list[int]) -> str:
    return "|" + "|".join(f" {_col(v, w)} " for v, w in zip(values, widths)) + "|"


def print_table(title: str, columns: list[str], rows: list[list[Any]]) -> None:
    widths = [max(len(c), max((len(str(r[i])) for r in rows), default=0))
              for i, c in enumerate(columns)]
    div = _divider(widths)
    print(f"\n{'â”€'*4} {title} {'â”€'*max(0, 60 - len(title))}")
    print(div)
    print(_row(columns, widths))
    print(div)
    for r in rows:
        print(_row(r, widths))
    print(div)


def save_results() -> None:
    with open(RESULTS_JSON, "w") as f:
        json.dump(ALL_RECORDS, f, indent=2)
    with open(RESULTS_CSV, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(ALL_RECORDS)
    print(f"\nResults written to {RESULTS_JSON} and {RESULTS_CSV} "
          f"({len(ALL_RECORDS)} records total)")


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# EXPERIMENT 1: Prompt variations
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def experiment_prompt_variations() -> None:
    print("\n" + "=" * 70)
    print(f"EXPERIMENT 1: Prompt Variations (model: nova-{DEFAULT_MODEL})")
    print("=" * 70)

    cfg = PROMPT_VARIATION_CONFIG
    rows = []

    for pv in PROMPT_VARIATIONS:
        print(f"  -> {pv['label']} ...", end=" ", flush=True)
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
            print("done")
            rows.append([
                pv["label"], rec["output_tokens"], rec["completion_reason"],
                rec["output_text"][:120].replace("\n", " "),
            ])
        else:
            print("FAILED")

    print_table(
        "Prompt Variations - Summary",
        ["Label", "Out Tokens", "Reason", "Output Preview (120 chars)"],
        rows,
    )

    print("\nâ”€â”€ Full outputs â”€â”€")
    for pv in PROMPT_VARIATIONS:
        matching = [r for r in ALL_RECORDS
                    if r["experiment"] == "prompt_variations" and r["label"] == pv["label"]]
        if matching:
            print(f"\n[{pv['label']}]")
            print(f"  PROMPT : {pv['prompt'][:100]}")
            print(f"  OUTPUT : {matching[-1]['output_text']}")


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# EXPERIMENT 2: Temperature
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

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
    print("\n" + "=" * 70)
    print("EXPERIMENT 2: Temperature Sweep")
    print("=" * 70)

    cfg = TEMPERATURE_CONFIG
    rows = []

    for temp in TEMPERATURE_VALUES:
        samples: list[str] = []
        for s in range(TEMPERATURE_SAMPLES_PER_VALUE):
            print(f"  -> temp={temp} sample {s+1}/{TEMPERATURE_SAMPLES_PER_VALUE} ...",
                  end=" ", flush=True)
            rec = invoke(
                model_key=DEFAULT_MODEL,
                prompt=TEMPERATURE_PROMPT,
                temperature=temp,
                top_p=cfg["top_p"],
                max_tokens=cfg["max_tokens"],
                experiment="temperature",
                label=f"temp_{temp}_s{s}",
            )
            if rec:
                print("done")
                samples.append(rec["output_text"])
            else:
                print("FAILED")

        if samples:
            rows.append([
                temp,
                len(samples),
                len(set(samples)),
                _lexical_overlap(samples),
                samples[0][:100].replace("\n", " "),
            ])

    print_table(
        "Temperature - Variability Summary",
        ["Temp", "Samples", "Distinct", "Avg Jaccard Overlap", "Sample 0 Preview"],
        rows,
    )


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# EXPERIMENT 3: max tokens
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def experiment_max_tokens() -> None:
    print("\n" + "=" * 70)
    print("EXPERIMENT 3: maxTokens Sweep")
    print("=" * 70)

    cfg = MAX_TOKEN_CONFIG
    rows = []

    for max_tok in MAX_TOKEN_VALUES:
        print(f"  -> maxTokens={max_tok} ...", end=" ", flush=True)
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
            print("done")
            truncated = rec["completion_reason"] == "max_tokens"
            rows.append([
                max_tok, rec["output_tokens"], rec["completion_reason"],
                "YES" if truncated else "no",
                rec["output_text"][:100].replace("\n", " "),
            ])
        else:
            print("FAILED")

    print_table(
        "maxTokens - Truncation Summary",
        ["Limit", "Actual Out Tokens", "Reason", "Truncated?", "Output Preview"],
        rows,
    )


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# EXPERIMENT 4: Data types
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def experiment_data_types() -> None:
    print("\n" + "=" * 70)
    print(f"EXPERIMENT 4: Data Types (model: nova-{DEFAULT_MODEL})")
    print("=" * 70)

    cfg = DATA_TYPE_CONFIG
    rows = []

    for item in DATA_TYPE_INPUTS:
        label = item["label"]
        print(f"  -> {label} ...", end=" ", flush=True)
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
            print("done")
            rows.append([
                label, item["task"][:40], rec["output_tokens"],
                rec["completion_reason"], rec["output_text"][:120].replace("\n", " "),
            ])
        else:
            print("FAILED")

    print_table(
        "Data Types - Results",
        ["Label", "Task (40 chars)", "Out Tokens", "Reason", "Output Preview"],
        rows,
    )

    print("\nâ”€â”€ Full outputs â”€â”€")
    for item in DATA_TYPE_INPUTS:
        matching = [r for r in ALL_RECORDS
                    if r["experiment"] == "data_types" and r["label"] == item["label"]]
        if matching:
            print(f"\n[{item['label']}]")
            print(f"  TASK   : {item['task']}")
            print(f"  OUTPUT : {matching[-1]['output_text']}")


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# EXPERIMENT 5: Micro vs. Lite
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def experiment_micro_vs_lite() -> None:
    print("\n" + "=" * 70)
    print("EXPERIMENT 5: Nova Micro vs. Nova Lite")
    print("=" * 70)

    cfg = COMPARISON_CONFIG
    rows = []

    for i, prompt in enumerate(COMPARISON_PROMPTS):
        label = f"prompt_{i}"
        for model_key in ("micro", "lite"):
            print(f"  -> {model_key} / {label} ...", end=" ", flush=True)
            rec = invoke(
                model_key=model_key,
                prompt=prompt,
                temperature=cfg["temperature"],
                top_p=cfg["top_p"],
                max_tokens=cfg["max_tokens"],
                experiment="micro_vs_lite",
                label=f"{model_key}_{label}",
            )
            if rec:
                print("done")
                rows.append([
                    label, model_key, rec["latency_ms"],
                    rec["input_tokens"], rec["output_tokens"],
                    rec["completion_reason"], f"${rec['approx_cost_usd']:.6f}",
                    rec["output_text"][:80].replace("\n", " "),
                ])
            else:
                print("FAILED")

    print_table(
        "Micro vs. Lite - Side-by-Side",
        ["Prompt", "Model", "Latency ms", "In Tok", "Out Tok",
         "Reason", "Est. Cost", "Output Preview"],
        rows,
    )

    print("\nâ”€â”€ Aggregate stats â”€â”€")
    for model_key in ("micro", "lite"):
        recs = [r for r in ALL_RECORDS
                if r["experiment"] == "micro_vs_lite" and r["model_key"] == model_key]
        if not recs:
            continue
        n = len(recs)
        print(f"  {model_key:6s}  "
              f"avg_latency={round(sum(r['latency_ms'] for r in recs) / n)}ms  "
              f"avg_output_tokens={round(sum(r['output_tokens'] for r in recs) / n, 1)}  "
              f"total_cost=${sum(r['approx_cost_usd'] for r in recs):.6f}")


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# ENTRY POINT
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

EXPERIMENT_MAP = {
    "prompt_variations": experiment_prompt_variations,
    "temperature":       experiment_temperature,
    "max_tokens":        experiment_max_tokens,
    "data_types":        experiment_data_types,
    "micro_vs_lite":     experiment_micro_vs_lite,
}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Nova Micro vs Lite experiment harness")
    parser.add_argument(
        "--exp",
        choices=list(EXPERIMENT_MAP.keys()) + ["all"],
        default="all",
        help="Which experiment to run (default: all)",
    )
    parser.add_argument("--debug", action="store_true", help="Print request bodies")
    args = parser.parse_args()
    DEBUG = args.debug

    to_run = list(EXPERIMENT_MAP.keys()) if args.exp == "all" else [args.exp]

    print(f"\nNova Experiment Harness - {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"Region : {REGION}")
    print(f"Models : {', '.join(MODELS.values())}")
    print(f"Running: {', '.join(to_run)}")

    for name in to_run:
        EXPERIMENT_MAP[name]()

    save_results()
    print("\nAll done.")