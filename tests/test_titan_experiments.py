"""Unit tests for titan_experiments: comparison logic, JSON log formatter,
retry/fallback behaviour, encryption, and the Lambda handler.

All AWS access is mocked; no credentials or network are needed.
Run with:  python3 -m unittest discover -s tests -v   (or: pytest tests)
"""

import io
import json
import logging
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ["AWS_XRAY_SDK_ENABLED"] = "false"  # keep tracing out of unit tests
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from botocore.exceptions import ClientError  # noqa: E402

import titan_experiments as te  # noqa: E402


def client_error(code: str, message: str = "boom", op: str = "Converse") -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": message},
         "ResponseMetadata": {"RequestId": "aws-req-1"}},
        op,
    )


def converse_response(text="hello", in_tok=10, out_tok=5, stop="end_turn"):
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "usage": {"inputTokens": in_tok, "outputTokens": out_tok},
        "stopReason": stop,
        "ResponseMetadata": {"RequestId": "bedrock-req-1"},
    }


def rec(model_key, prompt="prompt_0", latency=100, in_tok=10, out_tok=20,
        reason="end_turn", cost=0.001, text="some output\nwith newline", experiment="model_comparison"):
    return {
        "experiment": experiment, "model_key": model_key, "model_id": te.MODELS[model_key],
        "label": f"{model_key}_{prompt}", "latency_ms": latency, "input_tokens": in_tok,
        "output_tokens": out_tok, "completion_reason": reason,
        "approx_cost_usd": cost, "output_text": text,
    }


class BaseCase(unittest.TestCase):
    def setUp(self):
        te.ALL_RECORDS.clear()
        te._CLIENTS.clear()
        self._region = te.REGION
        self.addCleanup(setattr, te, "REGION", self._region)
        self.addCleanup(te.ALL_RECORDS.clear)


# ─────────────────────────────────────────────────────────────────────────────
# Config sanity
# ─────────────────────────────────────────────────────────────────────────────

class ConfigTests(BaseCase):
    def test_default_region_is_us_west_2(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HARNESS_REGION", None)
            import importlib
            reloaded = importlib.reload(te)
            self.assertEqual(reloaded.REGION, "us-west-2")

    def test_titan_models_present_with_exact_ids(self):
        self.assertEqual(te.MODELS["titan_lite"], "amazon.titan-text-lite-v1")
        self.assertEqual(te.MODELS["titan_express"], "amazon.titan-text-express-v1")
        self.assertEqual(te.MODELS["micro"], "us.amazon.nova-micro-v1:0")
        self.assertEqual(te.MODELS["lite"], "amazon.nova-lite-v1:0")

    def test_every_model_has_pricing(self):
        self.assertEqual(set(te.MODELS), set(te.PRICE_PER_1K_INPUT_TOKENS))
        self.assertEqual(set(te.MODELS), set(te.PRICE_PER_1K_OUTPUT_TOKENS))

    def test_cost_estimate(self):
        # 1000 in + 1000 out on titan_express = 0.0008 + 0.0016
        self.assertAlmostEqual(te._estimate_cost("titan_express", 1000, 1000), 0.0024)


# ─────────────────────────────────────────────────────────────────────────────
# JSON log formatter
# ─────────────────────────────────────────────────────────────────────────────

class JsonFormatterTests(BaseCase):
    def _record(self, msg="hello %s", args=("world",), level=logging.INFO, exc_info=None, **extra):
        r = logging.LogRecord("titan_experiments", level, __file__, 1, msg, args, exc_info)
        for k, v in extra.items():
            setattr(r, k, v)
        return r

    def test_emits_single_line_valid_json_with_base_fields(self):
        token = te.request_id_var.set("req-123")
        self.addCleanup(te.request_id_var.reset, token)
        line = te.JsonFormatter().format(self._record())
        self.assertNotIn("\n", line)
        data = json.loads(line)
        self.assertEqual(data["message"], "hello world")
        self.assertEqual(data["level"], "INFO")
        self.assertEqual(data["logger"], "titan_experiments")
        self.assertEqual(data["request_id"], "req-123")
        self.assertIn("timestamp", data)

    def test_default_request_id_placeholder(self):
        data = json.loads(te.JsonFormatter().format(self._record()))
        self.assertEqual(data["request_id"], "-")

    def test_includes_model_latency_and_token_extras(self):
        data = json.loads(te.JsonFormatter().format(self._record(
            model_id="amazon.nova-lite-v1:0", latency_ms=1234,
            input_tokens=11, output_tokens=22, bedrock_request_id="abc")))
        self.assertEqual(data["model_id"], "amazon.nova-lite-v1:0")
        self.assertEqual(data["latency_ms"], 1234)
        self.assertEqual(data["input_tokens"], 11)
        self.assertEqual(data["output_tokens"], 22)
        self.assertEqual(data["bedrock_request_id"], "abc")

    def test_non_serializable_extra_does_not_raise(self):
        data = json.loads(te.JsonFormatter().format(self._record(obj=object(), s={1, 2})))
        self.assertIsInstance(data["obj"], str)

    def test_exception_is_included(self):
        try:
            raise ValueError("kaboom")
        except ValueError:
            exc_info = sys.exc_info()
        data = json.loads(te.JsonFormatter().format(
            self._record(level=logging.ERROR, exc_info=exc_info)))
        self.assertIn("ValueError: kaboom", data["exception"])

    def test_extras_cannot_clobber_base_fields(self):
        data = json.loads(te.JsonFormatter().format(self._record(level_override="x")))
        self.assertEqual(data["level"], "INFO")

    def test_trace_id_included_when_present(self):
        with mock.patch.dict(os.environ, {"_X_AMZN_TRACE_ID": "Root=1-abc"}):
            data = json.loads(te.JsonFormatter().format(self._record()))
        self.assertEqual(data["trace_id"], "Root=1-abc")

    def test_non_ascii_preserved(self):
        line = te.JsonFormatter().format(self._record(msg="área km²", args=()))
        self.assertIn("km²", line)


class ConfigureLoggingTests(BaseCase):
    def tearDown(self):
        for h in list(te.logger.handlers):
            te.logger.removeHandler(h)

    def test_debug_flag_controls_level(self):
        te.configure_logging(debug=False)
        self.assertEqual(te.logger.level, logging.INFO)
        te.configure_logging(debug=True)
        self.assertEqual(te.logger.level, logging.DEBUG)

    def test_idempotent_single_handler_and_json_output(self):
        buf = io.StringIO()
        with mock.patch.object(sys, "stdout", buf):
            te.configure_logging()
            te.configure_logging()
            self.assertEqual(len(te.logger.handlers), 1)
            te.logger.info("evt", extra={"model_id": "m"})
        lines = buf.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["model_id"], "m")

    def test_debug_records_hidden_at_info(self):
        buf = io.StringIO()
        with mock.patch.object(sys, "stdout", buf):
            te.configure_logging(debug=False)
            te.logger.debug("hidden")
        self.assertEqual(buf.getvalue(), "")


# ─────────────────────────────────────────────────────────────────────────────
# Comparison logic
# ─────────────────────────────────────────────────────────────────────────────

class ComparisonTests(BaseCase):
    def test_rows_contain_required_fields_and_flatten_preview(self):
        rows = te.build_comparison_rows([rec("lite", text="a\nb" * 100)], preview_chars=10)
        self.assertEqual(list(rows[0]), te.COMPARISON_COLUMNS)
        self.assertEqual(rows[0]["model"], "lite")
        self.assertEqual(rows[0]["prompt"], "prompt_0")
        self.assertNotIn("\n", rows[0]["output_preview"])
        self.assertLessEqual(len(rows[0]["output_preview"]), 10)

    def test_rows_sorted_by_prompt_then_model_order(self):
        records = [
            rec("lite", "prompt_1"), rec("micro", "prompt_1"),
            rec("lite", "prompt_0"), rec("lite", "prompt_0"), rec("micro", "prompt_0"),
        ]
        got = [(r["prompt"], r["model"]) for r in te.build_comparison_rows(records)]
        self.assertEqual(got, [
            ("prompt_0", "micro"), ("prompt_0", "lite"), ("prompt_0", "lite"),
            ("prompt_1", "micro"), ("prompt_1", "lite"),
        ])

    def test_prompt_label_with_underscore_model_key(self):
        self.assertEqual(te._prompt_label(rec("lite", "prompt_3")), "prompt_3")

    def test_empty_records(self):
        self.assertEqual(te.build_comparison_rows([]), [])
        self.assertEqual(te.summarize_models([]), [])

    def test_summarize_models(self):
        records = [
            rec("micro", latency=100, in_tok=10, out_tok=20, cost=0.1),
            rec("micro", "prompt_1", latency=300, in_tok=20, out_tok=40, cost=0.2, reason="max_tokens"),
            rec("lite", latency=50, cost=0.5),
        ]
        by_model = {s["model_key"]: s for s in te.summarize_models(records)}
        micro = by_model["micro"]
        self.assertEqual(micro["calls"], 2)
        self.assertEqual(micro["avg_latency_ms"], 200)
        self.assertEqual(micro["avg_input_tokens"], 15.0)
        self.assertEqual(micro["avg_output_tokens"], 30.0)
        self.assertAlmostEqual(micro["total_cost_usd"], 0.3)
        self.assertEqual(micro["truncated_calls"], 1)
        self.assertEqual(by_model["lite"]["model_id"], "amazon.nova-lite-v1:0")
        self.assertNotIn("titan_lite", by_model)

    def test_find_missing_results(self):
        records = [rec("micro", "prompt_0"), rec("micro", "prompt_1")]
        missing = te.find_missing_results(records, ("micro", "lite"), 2)
        self.assertEqual(missing, ["lite_prompt_0", "lite_prompt_1"])
        self.assertEqual(te.find_missing_results(records, ("micro",), 2), [])

    def test_model_comparison_runs_all_four_models_per_prompt(self):
        calls = []

        def fake_invoke(**kw):
            calls.append((kw["model_key"], kw["label"]))
            r = rec(kw["model_key"], kw["label"][len(kw["model_key"]) + 1:])
            r["experiment"] = kw["experiment"]
            te.ALL_RECORDS.append(r)
            return r

        with mock.patch.object(te, "invoke", side_effect=fake_invoke):
            te.experiment_model_comparison()
        self.assertEqual(len(calls), 4 * len(te.COMPARISON_PROMPTS))
        self.assertEqual({m for m, _ in calls}, set(te.COMPARISON_MODEL_KEYS))

    def test_micro_vs_lite_unchanged_two_models(self):
        seen = set()

        def fake_invoke(**kw):
            seen.add(kw["model_key"])
            return None  # simulate failures; must not raise

        with mock.patch.object(te, "invoke", side_effect=fake_invoke):
            te.experiment_micro_vs_lite()
        self.assertEqual(seen, {"micro", "lite"})

    def test_incomplete_comparison_logs_warning(self):
        # Only micro succeeds; the rest "fail".
        def fake_invoke(**kw):
            if kw["model_key"] != "micro":
                return None
            r = rec("micro", kw["label"][len("micro_"):])
            r["experiment"] = kw["experiment"]
            te.ALL_RECORDS.append(r)
            return r

        with mock.patch.object(te, "invoke", side_effect=fake_invoke), \
                self.assertLogs("titan_experiments", level="WARNING") as cm:
            te.experiment_model_comparison()
        self.assertTrue(any(r.getMessage() == "comparison_incomplete" for r in cm.records))


# ─────────────────────────────────────────────────────────────────────────────
# invoke(): Converse, retries, errors, legacy fallback
# ─────────────────────────────────────────────────────────────────────────────

class InvokeTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.bedrock = mock.MagicMock()
        patcher = mock.patch.object(te, "get_client", return_value=self.bedrock)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleeper = mock.patch.object(te.time, "sleep")
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)

    def test_converse_success_builds_record_and_logs(self):
        self.bedrock.converse.return_value = converse_response("hi", 1000, 1000)
        with mock.patch.object(te, "KNOWN_EOL_MODELS", set()), \
                self.assertLogs("titan_experiments", level="INFO") as cm:
            r = te.invoke("titan_express", "p", temperature=0.5, experiment="e", label="l")
        self.assertEqual(r["output_text"], "hi")
        self.assertEqual(r["api"], "converse")
        self.assertEqual(r["total_tokens"], 2000)
        self.assertAlmostEqual(r["approx_cost_usd"], 0.0024)
        self.assertEqual(r["bedrock_request_id"], "bedrock-req-1")
        self.assertEqual(te.ALL_RECORDS, [r])
        kwargs = self.bedrock.converse.call_args.kwargs
        self.assertEqual(kwargs["modelId"], "amazon.titan-text-express-v1")
        ok = next(x for x in cm.records if x.getMessage() == "bedrock_invoke_success")
        self.assertEqual(ok.model_id, "amazon.titan-text-express-v1")
        self.assertEqual(ok.input_tokens, 1000)
        self.assertEqual(ok.output_tokens, 1000)
        self.assertIsInstance(ok.latency_ms, int)

    def test_temperature_clamped_to_valid_range(self):
        self.bedrock.converse.return_value = converse_response()
        te.invoke("lite", "p", temperature=0.0)
        self.assertEqual(self.bedrock.converse.call_args.kwargs["inferenceConfig"]["temperature"], 0.1)
        te.invoke("lite", "p", temperature=5.0)
        self.assertEqual(self.bedrock.converse.call_args.kwargs["inferenceConfig"]["temperature"], 1.0)

    def test_stop_sequences_passed_through(self):
        self.bedrock.converse.return_value = converse_response()
        te.invoke("lite", "p", stop_sequences=["END"])
        self.assertEqual(
            self.bedrock.converse.call_args.kwargs["inferenceConfig"]["stopSequences"], ["END"])

    def test_throttle_then_success_retries_with_backoff(self):
        self.bedrock.converse.side_effect = [
            client_error("ThrottlingException"), client_error("ThrottlingException"),
            converse_response()]
        with self.assertLogs("titan_experiments", level="WARNING") as cm:
            r = te.invoke("micro", "p")
        self.assertIsNotNone(r)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [1, 2])
        throttles = [x for x in cm.records if x.getMessage() == "bedrock_throttled"]
        self.assertEqual([t.attempt for t in throttles], [1, 2])

    def test_throttle_exhausted_returns_none_without_final_sleep(self):
        self.bedrock.converse.side_effect = client_error("ThrottlingException")
        with self.assertLogs("titan_experiments", level="ERROR") as cm:
            self.assertIsNone(te.invoke("micro", "p"))
        self.assertEqual(self.bedrock.converse.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertTrue(any(x.getMessage() == "bedrock_retries_exhausted" for x in cm.records))

    def test_access_denied_not_retried(self):
        self.bedrock.converse.side_effect = client_error("AccessDeniedException")
        with mock.patch.object(te, "KNOWN_EOL_MODELS", set()), \
                self.assertLogs("titan_experiments", level="ERROR") as cm:
            self.assertIsNone(te.invoke("titan_lite", "p"))
        self.assertEqual(self.bedrock.converse.call_count, 1)
        evt = cm.records[0]
        self.assertEqual(evt.getMessage(), "bedrock_access_denied")
        self.assertIn("amazon.titan-text-lite-v1", evt.hint)

    def test_validation_error_returns_none(self):
        self.bedrock.converse.side_effect = client_error("ValidationException", "bad param")
        with self.assertLogs("titan_experiments", level="ERROR"):
            self.assertIsNone(te.invoke("lite", "p"))
        self.assertEqual(te.ALL_RECORDS, [])

    def test_unexpected_error_returns_none(self):
        self.bedrock.converse.side_effect = client_error("InternalServerException")
        with self.assertLogs("titan_experiments", level="ERROR") as cm:
            self.assertIsNone(te.invoke("lite", "p"))
        self.assertEqual(cm.records[0].getMessage(), "bedrock_client_error")

    def test_parse_error_returns_none(self):
        self.bedrock.converse.return_value = {"output": {}}
        with self.assertLogs("titan_experiments", level="ERROR") as cm:
            self.assertIsNone(te.invoke("lite", "p"))
        self.assertEqual(cm.records[0].getMessage(), "bedrock_parse_error")

    def test_legacy_fallback_when_converse_unsupported(self):
        self.bedrock.converse.side_effect = client_error(
            "ValidationException", "This model doesn't support the converse API")
        body = io.BytesIO(json.dumps({
            "inputTextTokenCount": 7,
            "results": [{"tokenCount": 9, "outputText": " legacy out ", "completionReason": "LENGTH"}],
        }).encode())
        self.bedrock.invoke_model.return_value = {
            "body": body, "ResponseMetadata": {"RequestId": "legacy-req"}}
        with mock.patch.object(te, "KNOWN_EOL_MODELS", set()), \
                self.assertLogs("titan_experiments", level="WARNING") as cm:
            r = te.invoke("titan_lite", "p", max_tokens=50, temperature=0.4, top_p=0.8)
        self.assertEqual(r["api"], "invoke_model")
        self.assertEqual(r["output_text"], "legacy out")
        self.assertEqual((r["input_tokens"], r["output_tokens"]), (7, 9))
        self.assertEqual(r["completion_reason"], "max_tokens")  # LENGTH normalized
        self.assertEqual(r["bedrock_request_id"], "legacy-req")
        self.assertTrue(any(x.getMessage() == "converse_unsupported_fallback" for x in cm.records))
        sent = json.loads(self.bedrock.invoke_model.call_args.kwargs["body"])
        self.assertEqual(sent["inputText"], "p")
        self.assertEqual(sent["textGenerationConfig"]["maxTokenCount"], 50)
        self.assertEqual(sent["textGenerationConfig"]["topP"], 0.8)

    def test_unrelated_validation_error_does_not_fall_back(self):
        self.bedrock.converse.side_effect = client_error("ValidationException", "temperature too high")
        with mock.patch.object(te, "KNOWN_EOL_MODELS", set()), \
                self.assertLogs("titan_experiments", level="ERROR"):
            self.assertIsNone(te.invoke("titan_lite", "p"))
        self.bedrock.invoke_model.assert_not_called()

    def test_configured_legacy_model_skips_converse(self):
        body = io.BytesIO(json.dumps({
            "inputTextTokenCount": 1,
            "results": [{"tokenCount": 2, "outputText": "x", "completionReason": "FINISH"}],
        }).encode())
        self.bedrock.invoke_model.return_value = {"body": body}
        with mock.patch.object(te, "KNOWN_EOL_MODELS", set()), \
                mock.patch.object(te, "LEGACY_INVOKE_MODELS", {"titan_express"}):
            r = te.invoke("titan_express", "p")
        self.bedrock.converse.assert_not_called()
        self.assertEqual(r["completion_reason"], "end_turn")  # FINISH normalized
        self.assertEqual(r["api"], "invoke_model")


# ─────────────────────────────────────────────────────────────────────────────
# Secrets, encryption, S3
# ─────────────────────────────────────────────────────────────────────────────

class SecretsTests(BaseCase):
    def test_load_secret_config_parses_and_logs_only_keys(self):
        sm = mock.MagicMock()
        sm.get_secret_value.return_value = {
            "SecretString": json.dumps({"results_bucket": "b", "kms_key_arn": "arn:k"})}
        with mock.patch.object(te, "get_client", return_value=sm), \
                self.assertLogs("titan_experiments", level="INFO") as cm:
            cfg = te.load_secret_config("nova-harness/config")
        self.assertEqual(cfg["results_bucket"], "b")
        logged = " ".join(te.JsonFormatter().format(r) for r in cm.records)
        self.assertNotIn("arn:k", logged)
        self.assertIn("kms_key_arn", logged)

    def test_secret_fetch_failure_raises_config_error(self):
        sm = mock.MagicMock()
        sm.get_secret_value.side_effect = client_error("ResourceNotFoundException", op="GetSecretValue")
        with mock.patch.object(te, "get_client", return_value=sm), \
                self.assertLogs("titan_experiments", level="ERROR"), \
                self.assertRaises(te.ConfigError):
            te.load_secret_config("missing")

    def test_non_json_secret_rejected(self):
        sm = mock.MagicMock()
        sm.get_secret_value.return_value = {"SecretString": "not json"}
        with mock.patch.object(te, "get_client", return_value=sm), \
                self.assertRaises(te.ConfigError):
            te.load_secret_config("x")

    def test_non_object_secret_rejected(self):
        sm = mock.MagicMock()
        sm.get_secret_value.return_value = {"SecretString": "[1,2]"}
        with mock.patch.object(te, "get_client", return_value=sm), \
                self.assertRaises(te.ConfigError):
            te.load_secret_config("x")


class EncryptionTests(BaseCase):
    def setUp(self):
        super().setUp()
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.skipTest("cryptography not installed")
        self.kms = mock.MagicMock()
        self.kms.generate_data_key.return_value = {
            "Plaintext": b"k" * 32, "CiphertextBlob": b"wrapped-key", "KeyId": "arn:key"}
        self.kms.decrypt.return_value = {"Plaintext": b"k" * 32}
        p = mock.patch.object(te, "get_client", return_value=self.kms)
        p.start()
        self.addCleanup(p.stop)

    def test_round_trip_and_no_plaintext_in_envelope(self):
        blob = te.encrypt_bytes(b"secret results", "arn:key")
        self.assertNotIn(b"secret results", blob)
        self.assertEqual(te.decrypt_bytes(blob), b"secret results")
        gen = self.kms.generate_data_key.call_args.kwargs
        self.assertEqual(gen["KeySpec"], "AES_256")
        self.assertEqual(gen["EncryptionContext"], te.KMS_ENCRYPTION_CONTEXT)

    def test_tampered_ciphertext_fails(self):
        env = json.loads(te.encrypt_bytes(b"data", "arn:key"))
        import base64
        ct = bytearray(base64.b64decode(env["ciphertext"]))
        ct[0] ^= 1
        env["ciphertext"] = base64.b64encode(bytes(ct)).decode()
        with self.assertRaises(Exception):
            te.decrypt_bytes(json.dumps(env).encode())

    def test_save_results_encrypts_local_files(self):
        import tempfile
        te.ALL_RECORDS.append(rec("micro"))
        with tempfile.TemporaryDirectory() as d:
            cwd = os.getcwd()
            os.chdir(d)
            self.addCleanup(os.chdir, cwd)
            with self.assertLogs("titan_experiments", level="INFO"):
                paths = te.save_results(kms_key_id="arn:key")
            self.assertEqual(paths, ["nova_results.json.enc", "nova_results.csv.enc"])
            self.assertFalse(os.path.exists("nova_results.json"))
            self.assertEqual(json.loads(te.decrypt_file(paths[0]))[0]["model_key"], "micro")
            self.assertIn(b"experiment,model_key", te.decrypt_file(paths[1]))
            self.assertEqual(os.stat(paths[0]).st_mode & 0o777, 0o600)

    def test_save_results_requires_key(self):
        with self.assertRaises(te.ConfigError):
            te.save_results(kms_key_id=None)
        with self.assertRaises(te.ConfigError):
            te.save_results(kms_key_id=None, s3_bucket="b", encrypt=False)


class S3UploadTests(BaseCase):
    def test_put_object_uses_sse_kms_with_explicit_key(self):
        s3 = mock.MagicMock()
        with mock.patch.object(te, "get_client", return_value=s3), \
                self.assertLogs("titan_experiments", level="INFO"):
            uri = te.upload_results_to_s3(b"{}", "bkt", "results/r1/nova_results.json", "arn:key")
        self.assertEqual(uri, "s3://bkt/results/r1/nova_results.json")
        kw = s3.put_object.call_args.kwargs
        self.assertEqual(kw["ServerSideEncryption"], "aws:kms")
        self.assertEqual(kw["SSEKMSKeyId"], "arn:key")
        self.assertEqual(kw["Bucket"], "bkt")


# ─────────────────────────────────────────────────────────────────────────────
# CLI + Lambda handler
# ─────────────────────────────────────────────────────────────────────────────

class CliTests(BaseCase):
    def tearDown(self):
        for h in list(te.logger.handlers):
            te.logger.removeHandler(h)

    def test_missing_kms_key_fails_fast_before_any_bedrock_call(self):
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(te, "run_experiments") as run, \
                mock.patch.object(sys, "stdout", io.StringIO()):
            os.environ.pop("HARNESS_SECRET_ID", None)
            code = te.main(["--exp", "temperature"])
        self.assertEqual(code, 2)
        run.assert_not_called()

    def test_region_flag_overrides_default(self):
        with mock.patch.object(te, "run_experiments"), mock.patch.object(te, "save_results"), \
                mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(te.main(["--region", "us-east-1", "--no-encrypt"]), 0)
        self.assertEqual(te.REGION, "us-east-1")

    def test_exp_and_debug_flags_still_work(self):
        with mock.patch.object(te, "run_experiments") as run, \
                mock.patch.object(te, "save_results") as save, \
                mock.patch.object(sys, "stdout", io.StringIO()):
            code = te.main(["--exp", "max_tokens", "--debug", "--kms-key-id", "arn:key"])
        self.assertEqual(code, 0)
        run.assert_called_once_with(["max_tokens"])
        self.assertEqual(te.logger.level, logging.DEBUG)
        save.assert_called_once_with(kms_key_id="arn:key", s3_bucket=None, encrypt=True)

    def test_secret_supplies_key_and_bucket(self):
        secret = {"results_bucket": "bkt", "kms_key_arn": "arn:from-secret"}
        with mock.patch.object(te, "load_secret_config", return_value=secret), \
                mock.patch.object(te, "run_experiments"), \
                mock.patch.object(te, "save_results") as save, \
                mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(te.main(["--secret-id", "s"]), 0)
        save.assert_called_once_with(kms_key_id="arn:from-secret", s3_bucket="bkt", encrypt=True)

    def test_no_prints_remain_in_module(self):
        with open(te.__file__, encoding="utf-8") as f:
            source = f.read()
        self.assertNotIn("\n    print(", source)
        self.assertNotIn("\nprint(", source)
        self.assertNotIn(" print(", source)


class LambdaHandlerTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.ctx = SimpleNamespace(aws_request_id="lambda-req-1")
        self.s3 = mock.MagicMock()
        env = mock.patch.dict(os.environ, {"HARNESS_SECRET_ID": "arn:secret"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(lambda: [te.logger.removeHandler(h) for h in list(te.logger.handlers)])
        self.secret = {"results_bucket": "bkt", "kms_key_arn": "arn:key"}

    def _fake_run(self, names):
        te.ALL_RECORDS.clear()
        te.ALL_RECORDS.append(rec("micro"))
        return te.ALL_RECORDS

    def test_invalid_experiment_returns_400_without_touching_aws(self):
        with mock.patch.object(te, "load_secret_config") as sec, \
                mock.patch.object(sys, "stdout", io.StringIO()):
            out = te.lambda_handler({"experiment": "nope"}, self.ctx)
        self.assertEqual(out["statusCode"], 400)
        sec.assert_not_called()

    def test_runs_selected_experiment_and_uploads_json_with_kms(self):
        with mock.patch.object(te, "load_secret_config", return_value=self.secret), \
                mock.patch.object(te, "run_experiments", side_effect=self._fake_run) as run, \
                mock.patch.object(te, "get_client", return_value=self.s3), \
                mock.patch.object(sys, "stdout", io.StringIO()):
            out = te.lambda_handler({"experiment": "temperature"}, self.ctx)
        run.assert_called_once_with(["temperature"])
        self.assertEqual(out["statusCode"], 200)
        self.assertEqual(out["body"]["s3_uri"], "s3://bkt/results/lambda-req-1/nova_results.json")
        self.assertEqual(out["body"]["record_count"], 1)
        kw = self.s3.put_object.call_args.kwargs
        self.assertEqual(kw["ServerSideEncryption"], "aws:kms")
        self.assertEqual(kw["SSEKMSKeyId"], "arn:key")
        self.assertEqual(json.loads(kw["Body"])[0]["model_key"], "micro")

    def test_default_runs_all_experiments(self):
        with mock.patch.object(te, "load_secret_config", return_value=self.secret), \
                mock.patch.object(te, "run_experiments", side_effect=self._fake_run) as run, \
                mock.patch.object(te, "get_client", return_value=self.s3), \
                mock.patch.object(sys, "stdout", io.StringIO()):
            te.lambda_handler({}, self.ctx)
        run.assert_called_once_with(list(te.EXPERIMENT_MAP))

    def test_missing_secret_env_returns_500(self):
        os.environ.pop("HARNESS_SECRET_ID")
        with mock.patch.object(te, "run_experiments") as run, \
                mock.patch.object(sys, "stdout", io.StringIO()):
            out = te.lambda_handler({}, self.ctx)
        self.assertEqual(out["statusCode"], 500)
        run.assert_not_called()

    def test_incomplete_secret_returns_500(self):
        with mock.patch.object(te, "load_secret_config", return_value={"results_bucket": "b"}), \
                mock.patch.object(te, "run_experiments") as run, \
                mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(te.lambda_handler({}, self.ctx)["statusCode"], 500)
        run.assert_not_called()

    def test_request_id_in_every_log_line_and_reset_after(self):
        buf = io.StringIO()
        with mock.patch.object(te, "load_secret_config", return_value=self.secret), \
                mock.patch.object(te, "run_experiments", side_effect=self._fake_run), \
                mock.patch.object(te, "get_client", return_value=self.s3), \
                mock.patch.object(sys, "stdout", buf):
            te.lambda_handler({"experiment": "all", "debug": True}, self.ctx)
        lines = [json.loads(x) for x in buf.getvalue().splitlines()]
        self.assertTrue(lines)
        self.assertTrue(all(x["request_id"] == "lambda-req-1" for x in lines))
        self.assertEqual(te.request_id_var.get(), "-")

    def test_run_experiments_clears_records_between_invocations(self):
        te.ALL_RECORDS.append(rec("micro"))
        with mock.patch.dict(te.EXPERIMENT_MAP, {"temperature": lambda: None}):
            self.assertEqual(te.run_experiments(["temperature"]), [])


if __name__ == "__main__":
    unittest.main()