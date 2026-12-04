"""Offline checks for CLI discovery and argument validation."""

import json
import inspect
import types
import unittest
from typing import Any, get_args, get_origin, get_type_hints, Annotated, Literal, Union
from unittest.mock import patch

from pydantic import BaseModel
from typer.testing import CliRunner

from api import MtopClient, create_http_client
from api.cli import app
from api.cli_catalog import actions, describe, validate_arguments
from api.response import MtopResponse
from services.search.results import TextSearchQuery


def _sample_value(annotation: Any, name: str = "") -> Any:
    """Build minimal valid values for an offline service dispatch check."""
    if hasattr(annotation, "__value__"):
        return _sample_value(annotation.__value__, name)
    origin = get_origin(annotation)
    if origin is Annotated:
        return _sample_value(get_args(annotation)[0], name)
    if origin in (Union, types.UnionType):
        return _sample_value(next(arg for arg in get_args(annotation) if arg is not type(None)), name)
    if origin is Literal:
        return get_args(annotation)[0]
    if origin is list:
        return [_sample_value(get_args(annotation)[0])]
    if origin is dict:
        return {}
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return {
            field_name: _sample_value(field.annotation, field_name)
            for field_name, field in annotation.model_fields.items()
            if field.is_required()
        }
    if annotation is str:
        return "https://example.com/image.jpg" if name == "image_source" else "x"
    if annotation is int:
        return 1
    if annotation is float:
        return 1.0
    if annotation is bool:
        return False
    if annotation is Any:
        return {}
    raise AssertionError(f"No sample value for {name}: {annotation}")


class CliCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.http = create_http_client()
        self.catalog = actions(MtopClient(self.http))

    def tearDown(self) -> None:
        self.http.close()

    def test_typed_and_raw_actions_are_discoverable(self) -> None:
        self.assertIn("search.results.search_text", self.catalog)
        self.assertIn("trade.cart.call", self.catalog)
        metadata = describe("trade.cart.call", self.catalog["trade.cart.call"])
        self.assertTrue(any(item["api"].endswith("addCargo") for item in metadata["apis"]))

    def test_every_action_has_serializable_description(self) -> None:
        self.assertGreaterEqual(len(self.catalog), 100)
        for name, method in self.catalog.items():
            with self.subTest(action=name):
                self.assertEqual(json.loads(json.dumps(describe(name, method)))["action"], name)

    def test_every_raw_api_routes_to_its_registered_request(self) -> None:
        response = MtopResponse(ret=("SUCCESS",), data={}, raw={})
        checked = 0
        for name, method in self.catalog.items():
            if not name.endswith(".call"):
                continue
            service = method.__self__
            for spec in service.list_endpoints():
                with self.subTest(action=name, api=spec.api):
                    with patch.object(service._transport, "request", return_value=response) as request:
                        parsed = validate_arguments(method, {"api": spec.api, "data": {}})
                        self.assertIs(method(**parsed), response)
                    sent = request.call_args.args[0]
                    self.assertEqual((sent.api, sent.version, sent.method), (spec.api, spec.version, spec.method))
                checked += 1
        self.assertGreaterEqual(checked, 80)

    def test_every_typed_action_builds_a_request_offline(self) -> None:
        response = MtopResponse(
            ret=("SUCCESS",),
            data={
                "model": {"offerModel": {"offerDetail": {}}, "dataModel": {}},
                "data": {"imageId": "test-image-id"},
            },
            raw={},
        )
        checked = 0
        with patch("services.search.results.WirelessRecommendService._read_image", return_value=b"image"):
            for name, method in self.catalog.items():
                if name.endswith(".call"):
                    continue
                hints = get_type_hints(method)
                supplied = {
                    parameter.name: _sample_value(hints.get(parameter.name, Any), parameter.name)
                    for parameter in inspect.signature(method).parameters.values()
                    if parameter.default is inspect.Parameter.empty
                }
                with self.subTest(action=name):
                    with patch.object(self.catalog[name].__self__._transport, "request", return_value=response) as request:
                        result = method(**validate_arguments(method, supplied))
                    self.assertIsNotNone(result)
                    self.assertTrue(request.called)
                checked += 1
        self.assertGreaterEqual(checked, 100)

    def test_pydantic_query_is_validated_before_call(self) -> None:
        method = self.catalog["search.results.search_text"]
        parsed = validate_arguments(method, {"query": {"keywords": "收纳盒", "page_size": 2}})
        self.assertIsInstance(parsed["query"], TextSearchQuery)
        self.assertEqual(parsed["query"].page_size, 2)
        with self.assertRaisesRegex(ValueError, "校验失败"):
            validate_arguments(method, {"query": {"keywords": ""}})
        with self.assertRaisesRegex(ValueError, "未知参数"):
            validate_arguments(method, {"query": {"keywords": "收纳盒"}, "extra": 1})

    def test_cli_list_describe_and_invalid_call_are_json(self) -> None:
        runner = CliRunner()
        listed = runner.invoke(app, ["list", "--domain", "search"])
        self.assertEqual(listed.exit_code, 0)
        self.assertIn("search.results.search_text", [x["action"] for x in json.loads(listed.stdout)])
        described = runner.invoke(app, ["describe", "search.results.search_text"])
        self.assertEqual(described.exit_code, 0)
        self.assertIn("keywords", json.loads(described.stdout)["parameters"]["query"]["schema"]["properties"])
        invalid = runner.invoke(app, ["call", "search.results.search_text", "--args", '{"query":{"keywords":""}}'])
        self.assertEqual(invalid.exit_code, 1)
        self.assertEqual(json.loads(invalid.stderr)["error"]["type"], "ValueError")


if __name__ == "__main__":
    unittest.main()
