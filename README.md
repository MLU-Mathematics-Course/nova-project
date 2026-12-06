# Nova / Titan Experiment Harness

CLI experiment harness for Amazon Nova (Micro, Lite) and Amazon Titan Text G1
(Lite, Express) on Amazon Bedrock. Tests prompt variations, temperature,
max tokens, data-type handling, and side-by-side model comparison. It also
runs as an AWS Lambda function that uploads KMS-encrypted results to S3.

**Default region: `us-west-2`** (override with `--region` or `HARNESS_REGION`).

## Prerequisites

- Python 3.10+
- `pip install -r src/requirements.txt` (boto3 >= 1.34, aws-xray-sdk, cryptography)
- AWS credentials via `~/.aws/credentials`, `AWS_PROFILE`, or an instance/execution role
- Bedrock model access enabled **in us-west-2** for `amazon.nova-micro-v1:0`,
  `amazon.nova-lite-v1:0`, `amazon.titan-text-lite-v1`, `amazon.titan-text-express-v1`
- Permissions: see [`iam/harness-policy.json`](iam/harness-policy.json)

## CLI usage

```bash
# Results are KMS-encrypted at rest, so a key is required (fails fast otherwise)
python3 src/titan_experiments.py --kms-key-id arn:aws:kms:us-west-2:<ACCOUNT_ID>:key/<KEY_ID>

python3 src/titan_experiments.py --exp model_comparison --kms-key-id <key>   # 4-model comparison
python3 src/titan_experiments.py --exp temperature --kms-key-id <key>
python3 src/titan_experiments.py --debug --kms-key-id <key>                  # DEBUG log level
python3 src/titan_experiments.py --secret-id nova-harness/config            # key + bucket from Secrets Manager
python3 src/titan_experiments.py --exp max_tokens --no-encrypt               # local dev only, plaintext
```

Experiments (`--exp`): `prompt_variations`, `temperature`, `max_tokens`,
`data_types`, `micro_vs_lite`, `model_comparison` (Nova Micro, Nova Lite,
Titan Lite, Titan Express: latency, tokens, completion reason, estimated
cost, output preview), or `all` (default).

Other flags: `--region`, `--secret-id`, `--kms-key-id`, `--s3-bucket`, `--no-encrypt`.

## Output

- Local files are envelope-encrypted with KMS: `nova_results.json.enc` and
  `nova_results.csv.enc` (mode 0600). Decrypt (needs `kms:Decrypt`):
  ```bash
  python3 -c "import sys; sys.path.insert(0,'src'); import titan_experiments as t; \
  print(t.decrypt_file('nova_results.json.enc').decode())"
  ```
- With `--s3-bucket` (or a secret providing `results_bucket`), JSON is also uploaded with SSE-KMS.
- Logs are one JSON object per line on stdout (CloudWatch in Lambda) with `request_id`,
  `model_id`, `latency_ms`, token counts, and retry/error events.

## Configuration

Constants at the top of `src/titan_experiments.py`: `REGION`, `MODELS`,
`PRICE_PER_1K_INPUT_TOKENS` / `PRICE_PER_1K_OUTPUT_TOKENS` (approximate; verify
against https://aws.amazon.com/bedrock/pricing/), `LEGACY_INVOKE_MODELS`.

Secrets Manager secret `nova-harness/config` (JSON): `{"results_bucket": "...", "kms_key_arn": "..."}`.

## Deploy the Lambda (us-west-2)

```bash
sam build --use-container          # builds the cryptography wheel for Lambda's platform
sam deploy --guided --region us-west-2 --stack-name nova-harness
```

The stack creates the KMS key, a private SSE-KMS S3 bucket, the config secret,
a log group, a least-privilege role, and the function (X-Ray active tracing).

Run it:

```bash
aws lambda invoke --region us-west-2 --function-name nova-harness-harness \
  --cli-binary-format raw-in-base64-out \
  --payload '{"experiment": "model_comparison", "debug": false}' out.json && cat out.json
```

`experiment` is any `--exp` value (default `all`). The response contains the
`request_id` and the `s3_uri` of the uploaded JSON. A full `all` run makes ~60
Bedrock calls; the function timeout is 900 s.

## Running from SageMaker

The template deploys Lambda, not a SageMaker endpoint. To run the harness from
SageMaker (Studio terminal or notebook instance):

1. Attach `iam/harness-policy.json` (placeholders filled in) to the SageMaker execution role.
2. `pip install -r src/requirements.txt`
3. `python3 src/titan_experiments.py --region us-west-2 --secret-id nova-harness/config`

## Tests

```bash
python3 -m unittest discover -s tests -v   # no AWS access needed; all calls are mocked
```

## Project structure

```
.
├── src/titan_experiments.py        # CLI + Lambda handler
├── src/requirements.txt
├── iam/harness-policy.json         # least-privilege policy for CLI principals
├── template.yaml                   # SAM: Lambda, S3, KMS, Secrets Manager, IAM
├── tests/test_titan_experiments.py
└── README.md
```
