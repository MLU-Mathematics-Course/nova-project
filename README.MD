cat > README.md << 'EOF'
# Nova Experiment Harness

Experiment harness for Amazon Nova Micro and Nova Lite models via the Bedrock Converse API. Tests prompt variations, temperature, max tokens, data type handling, and side-by-side model comparison.

## Prerequisites

- **Python 3.10+** (uses `list[...]` type hints)
- **boto3 >= 1.34**
- **AWS credentials** configured (via `~/.aws/credentials`, `AWS_PROFILE`, or environment variables)
- **IAM permission**: `bedrock:InvokeModel` for Nova model ARNs
- Bedrock model access enabled for `amazon.nova-micro-v1:0` and `amazon.nova-lite-v1:0`

## Setup

```bash
pip install --upgrade boto3



# Run all experiments
python3 titan_experiments.py

# Run a specific experiment
python3 titan_experiments.py --exp temperature
python3 titan_experiments.py --exp prompt_variations
python3 titan_experiments.py --exp max_tokens
python3 titan_experiments.py --exp data_types
python3 titan_experiments.py --exp micro_vs_lite

# Enable debug output (print request bodies)
python3 titan_experiments.py --debug


```bash
cat > README.md << 'EOF'
# Nova Experiment Harness

Experiment harness for Amazon Nova Micro and Nova Lite models via the Bedrock Converse API. Tests prompt variations, temperature, max tokens, data type handling, and side-by-side model comparison.

## Prerequisites

- **Python 3.10+** (uses `list[...]` type hints)
- **boto3 >= 1.34**
- **AWS credentials** configured (via `~/.aws/credentials`, `AWS_PROFILE`, or environment variables)
- **IAM permission**: `bedrock:InvokeModel` for Nova model ARNs
- Bedrock model access enabled for `amazon.nova-micro-v1:0` and `amazon.nova-lite-v1:0`

## Setup

```bash
pip install --upgrade boto3
```

## Usage

```bash
# Run all experiments
python3 titan_experiments.py

# Run a specific experiment
python3 titan_experiments.py --exp temperature
python3 titan_experiments.py --exp prompt_variations
python3 titan_experiments.py --exp max_tokens
python3 titan_experiments.py --exp data_types
python3 titan_experiments.py --exp micro_vs_lite

# Enable debug output (print request bodies)
python3 titan_experiments.py --debug
```

## Experiments

| # | Experiment | Description | Output |
|---|-----------|-------------|--------|
| 1 | **Prompt Variations** | 5 prompt styles (vague, detailed, formatted, zero-shot, few-shot) | Full text output per prompt |
| 2 | **Temperature Sweep** | Tests `[0.1, 0.3, 0.7, 1.0]` with 3 samples each, measures lexical overlap | Variability summary table |
| 3 | **maxTokens Sweep** | Tests `[10, 30, 80, 200, 500]`, flags truncation | Truncation summary table |
| 4 | **Data Types** | Prose, JSON, CSV, code, table, non-English inputs | Full text output per type |
| 5 | **Micro vs. Lite** | Side-by-side comparison of Nova Micro and Nova Lite | Latency, cost, and output comparison |

## Output

Results are written to two files after every run:

- **`nova_results.json`** — Full JSON array of all experiment records
- **`nova_results.csv`** — CSV with headers: experiment, model_key, model_id, label, temperature, top_p, max_tokens, input_tokens, output_tokens, total_tokens, latency_ms, completion_reason, approx_cost_usd, output_text

## Configuration

Edit the constants at the top of `titan_experiments.py`:

- **`REGION`** — AWS region (default: `us-east-1`)
- **`MODELS`** — Model IDs for each model key
- **`PRICE_PER_1K_*`** — Token pricing for cost estimation
- **`DEFAULT_MODEL`** — Model used for experiments 1–4

## Project Structure

```
.
├── titan_experiments.py       # Main experiment harness
├── nova_results.json          # JSON output (generated)
├── nova_results.csv           # CSV output (generated)
└── README.md                  # This file
```
EOF
```

Then commit:

```bash
git add README.md
git commit -m "Add project README"
```