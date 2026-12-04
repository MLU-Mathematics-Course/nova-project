# nova-project

# Nova Experiment Harness

Experiment harness for Amazon Nova Micro and Nova Lite models via the Bedrock Converse API. Tests prompt variations, temperature, max tokens, data type handling, and side-by-side model comparison.

## Prerequisites

- **Python 3.10+** (uses `list[...]` type hints)
- **boto3 >= 1.34**
- **AWS credentials** configured (via `~/.aws/credentials`, `AWS_PROFILE`, or environment variables)
- **IAM permission**: `bedrock:InvokeModel` for both model ARNs in `us-east-1`
- Bedrock model access enabled for `amazon.nova-micro-v1:0` and `amazon.nova-lite-v1:0`

## Setup

```bash
pip install --upgrade boto3
