"""Expose the public SDK service methods as discoverable CLI actions."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any, get_type_hints

from pydantic import TypeAdapter, ValidationError

from api.client import MtopClient
from services._endpoint import EndpointGroup

DOMAINS = (
    "account", "ai", "home", "marketing", "platform", "product",
    "recommend", "search", "shop", "trade",
)


def actions(client: MtopClient) -> dict[str, Callable[..., Any]]:
    """Enumerate public methods without invoking a network request."""
    result: dict[str, Callable[..., Any]] = {}
    for domain_name in DOMAINS:
        domain = getattr(client, domain_name)
        for service_name, service in vars(domain).items():
            for method_name, method in inspect.getmembers(service, inspect.ismethod):
                if method_name.startswith("_") or method_name == "list_endpoints":
                    continue
                if method_name == "call" and not isinstance(service, EndpointGroup):
                    continue
                result[f"{domain_name}.{service_name}.{method_name}"] = method
    return dict(sorted(result.items()))


def describe(name: str, method: Callable[..., Any]) -> dict[str, Any]:
    """Return parameter JSON schemas and raw API names for one action."""
    signature = inspect.signature(method)
    hints = get_type_hints(method)
    parameters: dict[str, Any] = {}
    for parameter in signature.parameters.values():
        if parameter.name == "self":
            continue
        annotation = hints.get(parameter.name, Any)
        parameters[parameter.name] = {
            "required": parameter.default is inspect.Parameter.empty,
            "schema": TypeAdapter(annotation).json_schema(),
        }
        if parameter.default is not inspect.Parameter.empty:
            default = parameter.default
            parameters[parameter.name]["default"] = (
                default.model_dump(mode="json") if hasattr(default, "model_dump") else default
            )
    result: dict[str, Any] = {
        "action": name,
        "description": inspect.getdoc(method) or "",
        "parameters": parameters,
    }
    service = method.__self__
    if name.endswith(".call") and isinstance(service, EndpointGroup):
        result["apis"] = [
            {"api": spec.api, "version": spec.version, "method": spec.method}
            for spec in service.list_endpoints()
        ]
    return result


def validate_arguments(method: Callable[..., Any], supplied: dict[str, Any]) -> dict[str, Any]:
    """Validate top-level names and coerce Pydantic query models before calling."""
    signature = inspect.signature(method)
    hints = get_type_hints(method)
    unknown = sorted(set(supplied) - set(signature.parameters))
    if unknown:
        raise ValueError(f"未知参数: {', '.join(unknown)}")
    converted: dict[str, Any] = {}
    for name, value in supplied.items():
        try:
            converted[name] = TypeAdapter(hints.get(name, Any)).validate_python(value)
        except ValidationError as error:
            details = error.errors(include_input=False, include_url=False)
            raise ValueError(f"参数 {name} 校验失败: {details}") from error
    try:
        signature.bind(**converted)
    except TypeError as error:
        raise ValueError(str(error)) from error
    return converted
