#**Lesson One**
# Nova / Titan Experiment Harness - Project one

Production-ready standalone CLI and Lambda experiment harness for Amazon Bedrock.  
Compares **Amazon Nova Micro**, **Nova Lite**, and (legacy) Titan Text models using the Converse API, with structured logging, KMS encryption, Secrets Manager, X-Ray, and least-privilege IAM.

## Features
- Prompt variation, temperature, maxTokens, data-type, and multi-model comparison experiments
- Structured JSON logging (request ID, model, latency, tokens, cost, errors)
- KMS envelope encryption for local results + SSE-KMS for S3 uploads
- Secrets Manager for runtime configuration
- AWS X-Ray tracing
- Default region `us-west-2`
- SAM template for Lambda + encrypted S3 + IAM + Secrets Manager
- Comprehensive unit tests

## Quick Start

```bash
pip install -r src/requirements.txt

# Run all experiments (plaintext results)
python3 src/titan_experiments.py --exp all --no-encrypt

# Run a single experiment
python3 src/titan_experiments.py --exp model_comparison

# With encryption
python3 src/titan_experiments.py --kms-key-id arn:aws:kms:us-west-2:ACCOUNT:key/KEY_ID
