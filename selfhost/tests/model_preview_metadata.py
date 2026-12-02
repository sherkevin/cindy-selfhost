#!/usr/bin/env python3
"""Deterministic M08 metadata precedence / health projection tests.

No provider is contacted, no billing is performed, no real account or private
config is read.  Synthetic catalogs, synthetic user overrides and synthetic
health observations only.  Credentials are never accepted by the projection.

Run from the repository root:

    python selfhost/tests/model_preview_metadata.py -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from selfhost.models import model_metadata as mm  # noqa: E402

SECRET = "tok_M08Test+/=2f9b1c"
CLI = ROOT / "selfhost" / "models" / "model_cli.py"


def _tempdir() -> str:
    parent = os.environ.get("CINDY_MODEL_PREVIEW_TMP")
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
        return tempfile.mkdtemp(prefix="metadata-", dir=parent)
    return tempfile.mkdtemp(prefix="metadata-")


def _providers_document(*, preset_id: str = "p1", name: str = "Provider One") -> dict:
    return {
        "version": 1,
        "providers": [],
        "presets": [
            {
                "id": preset_id,
                "name": name,
                "models": [
                    {
                        "id": "m1",
                        "name": "Preset Model",
                        "contextWindow": 900,
                        "maxOutput": 90,
                        "supportsImageInput": False,
                    }
                ],
                "runtimes": {"claude-code": {"baseUrl": "https://example.invalid"}},
            }
        ],
    }


def _provider_models_document(*, provider_id: str = "p1", context: int = 1000) -> dict:
    return {
        "schemaVersion": 1,
        "generatedAt": "2026-10-30T00:00:00.000Z",
        "providers": {
            provider_id: [
                {
                    "id": "m1",
                    "name": "Catalog Model",
                    "contextWindow": context,
                    "maxOutput": 100,
                    "modalities": {"input": ["text", "image"], "output": ["text"]},
                    "supportsImageInput": True,
                    "reasoning": True,
                    "efforts": ["low", "high"],
                    "defaultEffort": "high",
                    "cost": {"input": 1, "output": 2, "cacheRead": 0.1, "cacheWrite": 0},
                }
            ]
        },
    }


def _row(result: dict, identity: str = "p1:m1") -> dict:
    return next(row for row in result["models"] if row["identity"] == identity)


def _three_models_docs() -> tuple[dict, dict]:
    providers = {"version": 1, "providers": [], "presets": []}
    provider_models = {
        "schemaVersion": 1,
        "providers": {
            "p1": [
                {"id": "available", "name": "Available"},
                {"id": "unavailable", "name": "Unavailable"},
                {"id": "missing", "name": "Missing"},
            ]
        },
    }
    return providers, provider_models


def _build(**kwargs) -> dict:
    docs = {
        "providers_document": _providers_document(),
        "provider_models_document": _provider_models_document(),
    }
    docs.update(kwargs)
    return mm.build_selector_catalog(**docs)


class PrecedenceTests(unittest.TestCase):
    def test_provider_catalog_beats_preset_and_records_sources(self) -> None:
        row = _row(_build())
        self.assertEqual(row["name"], "Catalog Model")
        self.assertEqual(row["nameSource"], "upstream-provider-catalog")
        self.assertEqual(row["contextWindow"], 1000)
        self.assertEqual(row["contextWindowSource"], "upstream-provider-catalog")
        self.assertEqual(row["maxOutputTokens"], 100)
        self.assertEqual(row["maxOutputTokensSource"], "upstream-provider-catalog")
        self.assertEqual(row["efforts"], ["low", "high"])
        self.assertEqual(row["defaultEffort"], "high")

    def test_observed_beats_catalog(self) -> None:
        row = _row(
            _build(observed_metadata={"p1:m1": {"contextWindow": 800, "name": "Observed"}})
        )
        self.assertEqual(row["contextWindow"], 800)
        self.assertEqual(row["contextWindowSource"], "provider-observed")
        self.assertEqual(row["name"], "Observed")
        self.assertEqual(row["nameSource"], "provider-observed")

    def test_force_beats_observed_but_requires_reason(self) -> None:
        result = _build(
            observed_metadata={"p1:m1": {"contextWindow": 800}},
            force_overrides={
                "p1:m1": {"reason": "verified provider correction", "fields": {"contextWindow": 750}}
            },
        )
        row = _row(result)
        self.assertEqual(row["contextWindow"], 750)
        self.assertEqual(row["contextWindowSource"], "verified-force-override")

        ignored = _build(
            observed_metadata={"p1:m1": {"contextWindow": 800}},
            force_overrides={"p1:m1": {"fields": {"contextWindow": 700}}},
        )
        self.assertEqual(_row(ignored)["contextWindow"], 800)
        self.assertTrue(
            any(item["code"] == "force-missing-reason" for item in ignored["catalog"]["warnings"])
        )

    def test_user_base_then_patch_then_per_agent(self) -> None:
        overrides = mm.parse_user_overrides(
            {
                "version": 1,
                "baseModels": {"m1": {"contextWindow": 700, "name": "User Base"}},
                "patches": {
                    "p1:m1": {
                        "base": {"contextWindow": 600},
                        "perAgent": {"claude-code": {"contextWindow": 500, "efforts": ["low"], "defaultEffort": "high"}},
                    }
                },
            }
        )
        row = _row(_build(overrides=overrides))
        self.assertEqual(row["contextWindow"], 500)
        self.assertEqual(row["contextWindowSource"], "user-override")
        self.assertEqual(row["name"], "User Base")
        self.assertEqual(row["efforts"], ["low"])
        # Explicit user default is adapted down to a supported effort, never upward.
        self.assertEqual(row["defaultEffort"], "low")
        self.assertEqual(row["defaultEffortSource"], "user-override")

    def test_empty_efforts_and_explicit_false_are_preserved(self) -> None:
        overrides = mm.parse_user_overrides(
            {
                "version": 1,
                "patches": {
                    "p1:m1": {
                        "base": {
                            "efforts": [],
                            "defaultEffort": "high",
                            "supportsImageInput": False,
                        }
                    }
                },
            }
        )
        row = _row(_build(overrides=overrides))
        self.assertEqual(row["efforts"], [])
        self.assertIsNone(row["defaultEffort"])
        self.assertEqual(row["defaultEffortSource"], "derived-no-efforts")
        self.assertFalse(row["supportsImageInput"])
        self.assertEqual(row["modalities"]["input"], ["text"])

    def test_max_output_alias_is_accepted(self) -> None:
        overrides = mm.parse_user_overrides(
            {"version": 1, "baseModels": {"m1": {"maxOutput": 123}}}
        )
        row = _row(_build(overrides=overrides))
        self.assertEqual(row["maxOutputTokens"], 123)
        self.assertEqual(row["maxOutputTokensSource"], "user-override")

    def test_inconsistent_context_limits_are_flagged_not_clamped(self) -> None:
        overrides = mm.parse_user_overrides(
            {"version": 1, "baseModels": {"m1": {"contextWindow": 50}}}
        )
        result = _build(overrides=overrides)
        row = _row(result)
        self.assertEqual(row["contextWindow"], 50)
        self.assertEqual(row["maxOutputTokens"], 100)
        self.assertTrue(
            any(
                item["code"] == "context-limit-inconsistent"
                for item in result["catalog"]["warnings"]
            )
        )

    def test_observed_metadata_arrays_and_objects_are_isolated(self) -> None:
        observed = {
            "p1:m1": {
                "status": ["active"],
                "efforts": {"low": True},
                "name": {"display": "Injected"},
                "defaultEffort": ["high"],
                "contextWindow": [100],
                "modalities": "text",
                "supportsImageInput": [],
                "group": "Valid Group",
                "apiKey": SECRET,
            }
        }
        result = _build(observed_metadata=observed)
        row = _row(result)
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(row["efforts"], ["low", "high"])
        self.assertEqual(row["name"], "Catalog Model")
        self.assertEqual(row["contextWindow"], 1000)
        self.assertTrue(row["supportsImageInput"])
        self.assertEqual(row["group"], "Valid Group")
        rendered = json.dumps(result)
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn('"display": "Injected"', rendered)
        self.assertTrue(result["catalog"]["warnings"])
        for issue in result["catalog"]["warnings"]:
            self.assertEqual(issue["severity"], "warning")
            self.assertLessEqual(len(issue["message"]), 300)
        unsupported = [
            item for item in result["catalog"]["warnings"] if item["code"] == "unsupported-field"
        ]
        self.assertTrue(unsupported)
        self.assertTrue(any("fieldHash" in item for item in unsupported))
        self.assertTrue(all("field" not in item for item in unsupported if "fieldHash" in item))

    def test_malformed_optional_feed_top_level_shapes_are_isolated(self) -> None:
        result = _build(
            observed_metadata=["not", "an", "object"],
            force_overrides={"p1:m1": ["not", "an", "object"]},
            overrides=[],
            health={},
            disabled=[],
            prices="not-an-object",
        )
        row = _row(result)
        self.assertEqual(row["contextWindow"], 1000)
        self.assertEqual(row["contextWindowSource"], "upstream-provider-catalog")
        warnings = result["catalog"]["warnings"]
        self.assertGreaterEqual(
            sum(1 for item in warnings if item["code"] == "invalid-optional-input"), 5
        )
        self.assertNotIn("not-an-object", json.dumps(result))
        for item in warnings:
            self.assertEqual(item["severity"], "warning")
            self.assertLessEqual(len(item["message"]), 300)

    def test_disabled_and_price_malformed_rows_preserve_valid_rows(self) -> None:
        providers, provider_models = _three_models_docs()
        disabled = mm.parse_disabled(
            {
                "disabledModels": {
                    "p1:available": ["yes"],
                    "p1:missing": {"value": True},
                    "p1:unavailable": True,
                },
                "disabledProviders": {"p1": [], "p2": True},
            }
        )
        prices = mm.parse_prices(
            {
                "schemaVersion": 1,
                "prices": {
                    "p1:available": {
                        "inputPerMtok": {"value": 1},
                        "outputPerMtok": 2,
                    },
                    "p1:missing": {
                        "inputPerMtok": 1,
                        "outputPerMtok": 2,
                        "currency": ["USD"],
                    },
                    "p1:unavailable": {
                        "inputPerMtok": 3,
                        "outputPerMtok": 4,
                    },
                },
            }
        )
        self.assertNotIn(SECRET, json.dumps(disabled.issues) + json.dumps(prices.issues))
        self.assertEqual(disabled.disabled_models, {"p1:unavailable"})
        self.assertEqual(disabled.disabled_providers, {"p2"})
        self.assertEqual(set(prices.prices), {"p1:unavailable"})
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            disabled=disabled,
            prices=prices,
        )
        rows = {row["identity"]: row for row in result["models"]}
        self.assertFalse(rows["p1:unavailable"]["selectable"])
        self.assertEqual(rows["p1:unavailable"]["disabled"], True)
        self.assertTrue(rows["p1:available"]["selectable"])
        self.assertEqual(rows["p1:available"]["priceSource"], "unknown")
        self.assertEqual(rows["p1:unavailable"]["priceSource"], "user-override")
        self.assertTrue(disabled.issues)
        self.assertTrue(prices.issues)
        for issue in disabled.issues + prices.issues:
            self.assertEqual(issue["severity"], "warning")

    def test_invalid_and_credential_like_override_fields_are_isolated(self) -> None:
        overrides = mm.parse_user_overrides(
            {
                "version": 1,
                "baseModels": {
                    "m1": {
                        "name": "Valid Name",
                        "contextWindow": -1,
                        "apiKey": SECRET,
                    }
                },
            }
        )
        result = _build(overrides=overrides)
        row = _row(result)
        self.assertEqual(row["name"], "Valid Name")
        self.assertEqual(row["contextWindow"], 1000)
        self.assertEqual(row["contextWindowSource"], "upstream-provider-catalog")
        rendered = json.dumps(result)
        self.assertNotIn(SECRET, rendered)
        codes = {item["code"] for item in result["overrides"]["errors"]}
        self.assertIn("invalid-field", codes)
        self.assertIn("unsupported-field", codes)


class IdentityTests(unittest.TestCase):
    def _same_name_documents(self) -> tuple[dict, dict]:
        providers = {
            "version": 1,
            "providers": [],
            "presets": [
                {"id": "provider-a", "name": "Same Provider", "models": []},
                {"id": "provider-b", "name": "Same Provider", "models": []},
            ],
        }
        provider_models = {
            "schemaVersion": 1,
            "providers": {
                "provider-a": [
                    {"id": "shared-model", "name": "Same Model", "contextWindow": 1000}
                ],
                "provider-b": [
                    {"id": "shared-model", "name": "Same Model", "contextWindow": 2000}
                ],
            },
        }
        return providers, provider_models

    def test_same_name_providers_are_never_merged(self) -> None:
        providers, provider_models = self._same_name_documents()
        overrides = mm.parse_user_overrides(
            {"version": 1, "patches": {"provider-a:shared-model": {"base": {"contextWindow": 111}}}}
        )
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            overrides=overrides,
        )
        self.assertEqual(len(result["models"]), 2)
        rows = {row["identity"]: row for row in result["models"]}
        self.assertEqual(rows["provider-a:shared-model"]["providerName"], "Same Provider")
        self.assertEqual(rows["provider-b:shared-model"]["providerName"], "Same Provider")
        self.assertEqual(rows["provider-a:shared-model"]["contextWindow"], 111)
        self.assertEqual(rows["provider-b:shared-model"]["contextWindow"], 2000)
        self.assertEqual(rows["provider-b:shared-model"]["contextWindowSource"], "upstream-provider-catalog")

    def test_provider_filter_uses_identity_not_display_name(self) -> None:
        providers, provider_models = self._same_name_documents()
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            provider_filter="provider-b",
        )
        self.assertEqual([row["identity"] for row in result["models"]], ["provider-b:shared-model"])

    def test_conflicting_duplicate_identity_is_skipped(self) -> None:
        provider_models = {
            "schemaVersion": 1,
            "providers": {
                "p1": [
                    {"id": "m1", "name": "A", "contextWindow": 100},
                    {"id": "m1", "name": "B", "contextWindow": 200},
                ]
            },
        }
        result = mm.build_selector_catalog(
            providers_document={},
            provider_models_document=provider_models,
        )
        self.assertEqual(result["models"], [])
        self.assertTrue(
            any(item["code"] == "duplicate-model-identity" for item in result["catalog"]["warnings"])
        )


class CatalogStateTests(unittest.TestCase):
    def test_unavailable_catalog_has_no_invented_rows(self) -> None:
        result = mm.build_selector_catalog(
            providers_document={},
            provider_models_document={"schemaVersion": 2},
        )
        self.assertEqual(result["catalog"]["state"], "unavailable")
        self.assertEqual(result["models"], [])
        self.assertTrue(result["catalog"]["warnings"])

    def test_preset_fallback_is_labelled(self) -> None:
        result = mm.build_selector_catalog(
            providers_document=_providers_document(),
            provider_models_document={"schemaVersion": 1, "providers": {}},
        )
        row = _row(result)
        self.assertEqual(result["catalog"]["state"], "fallback")
        self.assertEqual(row["contextWindow"], 900)
        self.assertEqual(row["contextWindowSource"], "upstream-preset-catalog")
        self.assertEqual(row["price"], None)
        self.assertEqual(row["priceSource"], "unknown")
        self.assertEqual(row["status"], "unknown")

    def test_fixed_upstream_catalog_deepseek_metadata(self) -> None:
        result = mm.build_selector_catalog(provider_filter="deepseek")
        row = _row(result, "deepseek:deepseek-flash")
        self.assertEqual(result["catalog"]["state"], "available")
        self.assertEqual(row["providerName"], "DeepSeek")
        self.assertEqual(row["name"], "DeepSeek V4.1 Flash")
        self.assertEqual(row["contextWindow"], 1_000_000)
        self.assertEqual(row["contextWindowSource"], "upstream-provider-catalog")
        self.assertEqual(row["maxOutputTokens"], 384_000)
        self.assertEqual(row["price"]["inputPerMtok"], 0.3)
        self.assertEqual(row["price"]["outputPerMtok"], 1.2)
        self.assertEqual(row["priceSource"], "upstream-provider-catalog")
        self.assertIsNone(row["price"]["currency"])
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(row["health"], {
            "state": "unknown",
            "reason": None,
            "category": "unobserved",
            "description": mm.HEALTH_CATEGORIES["unobserved"],
            "checkedAt": None,
            "httpStatus": None,
            "source": "none",
        })

    def test_missing_metadata_is_unknown_not_invented(self) -> None:
        provider_models = {
            "schemaVersion": 1,
            "providers": {"p1": [{"id": "m1", "name": "Bare"}]},
        }
        result = mm.build_selector_catalog(
            providers_document={},
            provider_models_document=provider_models,
        )
        row = _row(result)
        self.assertIsNone(row["contextWindow"])
        self.assertEqual(row["contextWindowSource"], "unknown")
        self.assertIsNone(row["maxOutputTokens"])
        self.assertEqual(row["maxOutputTokensSource"], "unknown")
        self.assertIsNone(row["price"])
        self.assertEqual(row["priceSource"], "unknown")
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(row["health"]["state"], "unknown")
        self.assertEqual(row["displayName"], "Bare")


class PriceSourceTests(unittest.TestCase):
    def test_catalog_and_user_price_sources(self) -> None:
        row = _row(_build())
        self.assertEqual(row["priceSource"], "upstream-provider-catalog")
        self.assertEqual(row["price"]["cacheReadPerMtok"], 0.1)
        prices = mm.parse_prices(
            {
                "schemaVersion": 1,
                "prices": {
                    "p1:m1": {
                        "inputPerMtok": 9,
                        "outputPerMtok": 10,
                        "currency": "USD",
                        "unit": "per_mtok",
                    }
                },
            }
        )
        row = _row(_build(prices=prices))
        self.assertEqual(row["priceSource"], "user-override")
        self.assertEqual(row["price"]["inputPerMtok"], 9)
        self.assertIsNone(row["price"]["cacheReadPerMtok"])
        self.assertEqual(row["price"]["currency"], "USD")
        self.assertEqual(_build(prices=prices)["prices"]["applied"], 1)

    def test_invalid_price_is_isolated(self) -> None:
        prices = mm.parse_prices(
            {
                "schemaVersion": 1,
                "prices": {
                    "p1:m1": {"inputPerMtok": -1, "outputPerMtok": 2},
                    "p1:missing": {"inputPerMtok": 1},
                },
            }
        )
        result = _build(prices=prices)
        row = _row(result)
        self.assertEqual(row["priceSource"], "upstream-provider-catalog")
        self.assertTrue(result["prices"]["errors"])
        self.assertNotIn(SECRET, json.dumps(result))


class HealthDisabledTests(unittest.TestCase):
    def _three_models(self) -> tuple[dict, dict]:
        providers = {"version": 1, "providers": [], "presets": []}
        provider_models = {
            "schemaVersion": 1,
            "providers": {
                "p1": [
                    {"id": "available", "name": "Available"},
                    {"id": "unavailable", "name": "Unavailable"},
                    {"id": "missing", "name": "Missing"},
                ]
            },
        }
        return providers, provider_models

    def test_health_projection_available_unavailable_unknown(self) -> None:
        providers, provider_models = self._three_models()
        health = mm.parse_health(
            {
                "schemaVersion": 1,
                "observations": {
                    "p1:available": {"state": "available", "checkedAt": "2026-12-02T00:00:00Z"},
                    "p1:unavailable": {
                        "state": "unavailable",
                        "reason": "provider_unavailable",
                        "httpStatus": 503,
                        "checkedAt": "2026-12-02T00:00:00Z",
                    },
                },
            }
        )
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            health=health,
        )
        rows = {row["identity"]: row for row in result["models"]}
        self.assertEqual(rows["p1:available"]["health"]["state"], "available")
        self.assertEqual(rows["p1:available"]["health"]["category"], "available")
        self.assertEqual(
            rows["p1:available"]["health"]["description"],
            mm.HEALTH_CATEGORIES["available"],
        )
        self.assertTrue(rows["p1:available"]["selectable"])
        self.assertEqual(rows["p1:unavailable"]["health"]["reason"], "provider_unavailable")
        self.assertEqual(rows["p1:unavailable"]["health"]["category"], "provider_unavailable")
        self.assertEqual(
            rows["p1:unavailable"]["health"]["description"],
            "The provider reported a temporary service problem.",
        )
        self.assertEqual(rows["p1:unavailable"]["health"]["httpStatus"], 503)
        self.assertFalse(rows["p1:unavailable"]["selectable"])
        self.assertEqual(rows["p1:unavailable"]["blockedReason"], "health-unavailable")
        self.assertEqual(rows["p1:missing"]["health"]["state"], "unknown")
        self.assertIsNone(rows["p1:missing"]["health"]["reason"])
        self.assertEqual(rows["p1:missing"]["health"]["category"], "unobserved")
        self.assertIsNone(rows["p1:missing"]["health"]["checkedAt"])
        self.assertTrue(rows["p1:missing"]["selectable"])
        self.assertEqual(result["health"]["counts"], {"available": 1, "unavailable": 1, "unknown": 1})

    def test_health_category_allowlist_redacts_supplier_diagnostics(self) -> None:
        providers, provider_models = self._three_models()
        diagnostic = "upstream says: invalid key " + SECRET + " contact support"
        health = mm.parse_health(
            {
                "schemaVersion": 1,
                "observations": {
                    "p1:unavailable": {"state": "unavailable", "reason": diagnostic},
                    "p1:available": {"state": "available", "reason": "auth"},
                },
            }
        )
        rendered_issues = json.dumps(health.issues)
        self.assertNotIn(diagnostic, rendered_issues)
        self.assertNotIn(SECRET, rendered_issues)
        self.assertTrue(any(item["code"] == "health-category-rejected" for item in health.issues))
        self.assertTrue(all(item["severity"] == "warning" for item in health.issues))
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            health=health,
        )
        rendered = json.dumps(result)
        self.assertNotIn(diagnostic, rendered)
        self.assertNotIn(SECRET, rendered)
        unavailable = _row(result, "p1:unavailable")["health"]
        self.assertEqual(unavailable["state"], "unavailable")
        self.assertEqual(unavailable["category"], "unspecified")
        self.assertEqual(unavailable["reason"], "unspecified")
        self.assertEqual(unavailable["description"], mm.HEALTH_CATEGORIES["unspecified"])
        available = _row(result, "p1:available")["health"]
        self.assertEqual(available["category"], "available")
        self.assertEqual(available["description"], mm.HEALTH_CATEGORIES["available"])
        self.assertIsNone(available["reason"])

    def test_health_category_must_match_unavailable_state(self) -> None:
        providers, provider_models = self._three_models()
        health = mm.parse_health(
            {
                "schemaVersion": 1,
                "observations": {
                    "p1:unavailable": {"state": "unavailable", "category": "available"},
                },
            }
        )
        self.assertTrue(
            any(item["code"] == "health-category-state-mismatch" for item in health.issues)
        )
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            health=health,
        )
        row = _row(result, "p1:unavailable")["health"]
        self.assertEqual(row["state"], "unavailable")
        self.assertEqual(row["category"], "unspecified")
        self.assertEqual(row["description"], mm.HEALTH_CATEGORIES["unspecified"])

    def test_health_category_alias_maps_to_allowlist(self) -> None:
        providers, provider_models = self._three_models()
        health = mm.parse_health(
            {
                "schemaVersion": 1,
                "observations": {
                    "p1:unavailable": {"state": "unavailable", "reason": "auth"},
                },
            }
        )
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            health=health,
        )
        row = _row(result, "p1:unavailable")["health"]
        self.assertEqual(row["category"], "auth_rejected")
        self.assertEqual(row["reason"], "auth_rejected")
        self.assertEqual(row["description"], mm.HEALTH_CATEGORIES["auth_rejected"])

    def test_malformed_health_enum_and_scalar_slots_are_isolated(self) -> None:
        providers, provider_models = self._three_models()
        health = mm.parse_health(
            {
                "schemaVersion": 1,
                "observations": {
                    # An array in the state enum rejects only this row.
                    "p1:available": {"state": ["available"]},
                    # An object in the state enum also rejects only this row.
                    "p1:missing": {"state": {"value": "available"}},
                    # Bad category/scalar values isolate the fields, keep the row.
                    "p1:unavailable": {
                        "state": "unavailable",
                        "reason": ["provider_unavailable"],
                        "checkedAt": "upstream says down " + SECRET,
                        "httpStatus": [503],
                        "extra": {"diagnostic": SECRET},
                    },
                },
            }
        )
        self.assertNotIn(SECRET, json.dumps(health.issues))
        codes = {item["code"] for item in health.issues}
        self.assertIn("invalid-field", codes)
        self.assertIn("health-category-invalid", codes)
        self.assertIn("unsupported-field", codes)
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            health=health,
        )
        rows = {row["identity"]: row for row in result["models"]}
        self.assertEqual(rows["p1:available"]["health"]["state"], "unknown")
        self.assertEqual(rows["p1:missing"]["health"]["state"], "unknown")
        self.assertEqual(rows["p1:unavailable"]["health"]["state"], "unavailable")
        self.assertEqual(rows["p1:unavailable"]["health"]["category"], "unspecified")
        self.assertIsNone(rows["p1:unavailable"]["health"]["checkedAt"])
        self.assertIsNone(rows["p1:unavailable"]["health"]["httpStatus"])
        self.assertNotIn(SECRET, json.dumps(result))
        for issue in health.issues:
            self.assertEqual(issue["severity"], "warning")
            self.assertLessEqual(len(issue["message"]), 300)

    def test_invalid_health_observation_stays_unknown(self) -> None:
        providers, provider_models = self._three_models()
        health = mm.parse_health(
            {
                "schemaVersion": 1,
                "observations": {"p1:available": {"state": "sometimes", "reason": "?"}},
            }
        )
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            health=health,
        )
        row = _row(result, "p1:available")
        self.assertEqual(row["health"]["state"], "unknown")
        self.assertEqual(row["health"]["source"], "none")
        self.assertTrue(result["health"]["errors"])

    def test_disabled_model_and_provider_are_explicit(self) -> None:
        providers, provider_models = self._three_models()
        disabled = mm.parse_disabled(
            {
                "disabledModels": {"p1:available": True},
                "disabledProviders": {"p1": True},
            }
        )
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            disabled=disabled,
            health=mm.parse_health(
                {
                    "schemaVersion": 1,
                    "observations": {"p1:available": {"state": "available"}},
                }
            ),
        )
        rows = {row["identity"]: row for row in result["models"]}
        self.assertFalse(rows["p1:available"]["selectable"])
        self.assertEqual(rows["p1:available"]["blockedReason"], "disabled-provider")
        self.assertEqual(rows["p1:available"]["health"]["state"], "available")
        self.assertTrue(all(not row["selectable"] for row in result["models"]))
        self.assertEqual(result["disabled"]["providers"], 1)
        self.assertEqual(result["disabled"]["models"], 1)

    def test_retired_force_status_blocks_selection(self) -> None:
        providers, provider_models = self._three_models()
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            force_overrides={
                "p1:available": {
                    "reason": "upstream retired this model",
                    "fields": {"status": "retired"},
                }
            },
        )
        row = _row(result, "p1:available")
        self.assertEqual(row["status"], "retired")
        self.assertEqual(row["statusSource"], "verified-force-override")
        self.assertFalse(row["selectable"])
        self.assertEqual(row["blockedReason"], "retired")
        self.assertEqual(row["health"]["state"], "unknown")

    def test_deprecated_status_remains_selectable_and_health_unknown(self) -> None:
        providers, provider_models = self._three_models()
        overrides = mm.parse_user_overrides(
            {"version": 1, "patches": {"p1:available": {"base": {"status": "deprecated"}}}}
        )
        result = mm.build_selector_catalog(
            providers_document=providers,
            provider_models_document=provider_models,
            overrides=overrides,
        )
        row = _row(result, "p1:available")
        self.assertEqual(row["status"], "deprecated")
        self.assertTrue(row["selectable"])
        self.assertEqual(row["health"]["state"], "unknown")


class OverrideValidationTests(unittest.TestCase):
    def test_noncanonical_patch_key_is_isolated(self) -> None:
        overrides = mm.parse_user_overrides(
            {"version": 1, "patches": {"p%2Da:m1": {"base": {"contextWindow": 1}}}}
        )
        result = _build(overrides=overrides)
        self.assertEqual(_row(result)["contextWindow"], 1000)
        self.assertTrue(any(item["code"] == "invalid-key" for item in result["overrides"]["errors"]))

    def test_unknown_patch_is_dormant(self) -> None:
        overrides = mm.parse_user_overrides(
            {"version": 1, "patches": {"p1:not-in-catalog": {"base": {"contextWindow": 1}}}}
        )
        result = _build(overrides=overrides)
        self.assertEqual(result["overrides"]["applied"], 0)
        self.assertEqual(result["overrides"]["dormant"], 1)
        self.assertEqual(_row(result)["contextWindow"], 1000)

    def test_version_must_be_one(self) -> None:
        with self.assertRaises(mm.MetadataError) as caught:
            mm.parse_user_overrides({"version": 2})
        self.assertEqual(caught.exception.code, "OVERRIDES_VERSION_INVALID")

    def test_override_section_cannot_add_credentials(self) -> None:
        overrides = mm.parse_user_overrides(
            {
                "version": 1,
                "baseModels": {"m1": {"ANTHROPIC_AUTH_TOKEN": SECRET}},
            }
        )
        result = _build(overrides=overrides)
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertTrue(any(item["field"] == "ANTHROPIC_AUTH_TOKEN" for item in result["overrides"]["errors"]))


class ExampleInputTests(unittest.TestCase):
    def test_examples_parse_and_apply_to_fixed_catalog(self) -> None:
        models = ROOT / "selfhost" / "models"
        overrides = mm.load_user_overrides(models / "metadata-overrides.example.json")
        health = mm.load_health(models / "health-observations.example.json")
        disabled = mm.load_disabled(models / "disabled-models.example.json")
        prices = mm.load_prices(models / "prices.example.json")
        self.assertEqual(overrides.issues, [])
        self.assertEqual(health.issues, [])
        self.assertEqual(disabled.issues, [])
        self.assertEqual(prices.issues, [])
        result = mm.build_selector_catalog(
            overrides=overrides,
            health=health,
            disabled=disabled,
            prices=prices,
            provider_filter="deepseek",
        )
        flash = _row(result, "deepseek:deepseek-flash")
        deep = _row(result, "deepseek:deepseek-v4-pro")
        self.assertEqual(flash["name"], "DeepSeek Flash (local label)")
        self.assertEqual(flash["nameSource"], "user-override")
        self.assertEqual(flash["priceSource"], "user-override")
        self.assertEqual(flash["price"]["currency"], "USD")
        self.assertTrue(flash["selectable"])
        self.assertFalse(flash["supportsImageInput"])
        self.assertEqual(flash["modalities"]["input"], ["text"])
        self.assertEqual(deep["disabled"], True)
        self.assertFalse(deep["selectable"])
        self.assertEqual(deep["blockedReason"], "disabled-model")
        self.assertEqual(deep["health"]["state"], "unavailable")
        self.assertEqual(deep["health"]["httpStatus"], 503)


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="metadata-cli-", dir=_tempdir())
        self.root = Path(self._dir.name)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _write(self, name: str, document: dict) -> Path:
        path = self.root / name
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def _run(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        base_env = dict(os.environ)
        base_env.pop("CINDY_MODEL_CONFIG_DIR", None)
        if env:
            base_env.update(env)
        return subprocess.run(
            [sys.executable, str(CLI), "catalog", *args],
            cwd=str(ROOT),
            env=base_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_catalog_cli_with_synthetic_inputs_and_no_credentials(self) -> None:
        providers = self._write("providers.json", _providers_document())
        provider_models = self._write("provider-models.json", _provider_models_document())
        overrides = self._write(
            "overrides.json",
            {"version": 1, "patches": {"p1:m1": {"base": {"contextWindow": 555}}}},
        )
        healthy = self._write(
            "health.json",
            {"schemaVersion": 1, "observations": {"p1:m1": {"state": "unavailable", "reason": "auth"}}},
        )
        disabled = self._write("disabled.json", {"disabledModels": {"p1:m1": False}})
        prices = self._write(
            "prices.json",
            {"schemaVersion": 1, "prices": {"p1:m1": {"inputPerMtok": 3, "outputPerMtok": 4}}},
        )
        completed = self._run(
            "--catalog",
            str(providers),
            "--provider-models",
            str(provider_models),
            "--overrides",
            str(overrides),
            "--health",
            str(healthy),
            "--disabled",
            str(disabled),
            "--prices",
            str(prices),
            env={"ANTHROPIC_AUTH_TOKEN": SECRET},
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = json.loads(completed.stdout)
        row = _row(output)
        self.assertEqual(row["contextWindow"], 555)
        self.assertEqual(row["contextWindowSource"], "user-override")
        self.assertEqual(row["priceSource"], "user-override")
        self.assertEqual(row["health"]["state"], "unavailable")
        self.assertFalse(row["selectable"])
        self.assertNotIn(SECRET, completed.stdout + completed.stderr)

    def test_catalog_cli_missing_fixed_catalog_reports_unavailable(self) -> None:
        completed = self._run(
            "--catalog",
            str(self.root / "missing-presets.json"),
            "--provider-models",
            str(self.root / "missing-models.json"),
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = json.loads(completed.stdout)
        self.assertEqual(output["catalog"]["state"], "unavailable")
        self.assertEqual(output["models"], [])
        self.assertTrue(output["catalog"]["warnings"])

    def test_catalog_cli_invalid_override_file_is_explicit(self) -> None:
        providers = self._write("providers.json", _providers_document())
        provider_models = self._write("provider-models.json", _provider_models_document())
        bad = self._write("bad-overrides.json", {"version": 2, "baseModels": {}})
        completed = self._run(
            "--catalog",
            str(providers),
            "--provider-models",
            str(provider_models),
            "--overrides",
            str(bad),
        )
        self.assertEqual(completed.returncode, 2)
        error = json.loads(completed.stderr)["error"]
        self.assertEqual(error["code"], "OVERRIDES_VERSION_INVALID")
        self.assertNotIn(SECRET, completed.stderr)

    def test_catalog_cli_provider_filter(self) -> None:
        providers = self._write("providers.json", _providers_document())
        provider_models = self._write("provider-models.json", _provider_models_document())
        completed = self._run(
            "--catalog",
            str(providers),
            "--provider-models",
            str(provider_models),
            "--provider",
            "p1",
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = json.loads(completed.stdout)
        self.assertEqual([row["identity"] for row in output["models"]], ["p1:m1"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
