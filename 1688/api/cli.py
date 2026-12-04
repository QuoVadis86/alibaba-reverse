"""Machine-readable command line access to the 1688 SDK."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import requests
import typer

from api import MtopClient, create_http_client
from api.cli_catalog import actions, describe as describe_action, validate_arguments
from api.exceptions import MtopError
from api.response import MtopResponse

app = typer.Typer(help="1688 MTOP SDK 的 JSON 命令行入口", no_args_is_help=True)


def _print_json(value: Any, *, error: bool = False) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, separators=(",", ":")), err=error)


def _fail(message: str, *, kind: str = "CLI_ERROR") -> None:
    _print_json({"error": {"type": kind, "message": message}}, error=True)
    raise typer.Exit(code=1)


def _load_args(args_json: str | None, args_file: str | None) -> dict[str, Any]:
    if args_json is not None and args_file is not None:
        _fail("--args 与 --args-file 只能使用一个")
    try:
        if args_file == "-":
            content = sys.stdin.read()
        elif args_file is not None:
            content = Path(args_file).read_text(encoding="utf-8")
        else:
            content = args_json if args_json is not None else "{}"
        value = json.loads(content)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        _fail(f"参数不是可读取的 JSON: {error.__class__.__name__}")
    if not isinstance(value, dict):
        _fail("参数 JSON 顶层必须是对象")
    return value


@app.command("list")
def list_actions(domain: str | None = typer.Option(None, help="按业务域过滤，如 search")) -> None:
    """列出所有 SDK 方法及原始 MTOP 调用入口；不发网络请求。"""
    with create_http_client() as http:
        catalog = actions(MtopClient(http))
        if domain is not None and domain not in {name.split(".")[0] for name in catalog}:
            _fail(f"未知业务域: {domain}")
        result = []
        for name, method in catalog.items():
            if domain is not None and not name.startswith(f"{domain}."):
                continue
            entry = {"action": name, "description": (method.__doc__ or "").strip()}
            if name.endswith(".call"):
                entry["raw_api_count"] = len(method.__self__.list_endpoints())
            result.append(entry)
        _print_json(result)


@app.command("describe")
def describe(name: str) -> None:
    """查看一个 action 的参数 JSON Schema 和支持的原始 API。"""
    with create_http_client() as http:
        method = actions(MtopClient(http)).get(name)
        if method is None:
            _fail(f"未知 action: {name}")
        _print_json(describe_action(name, method))


@app.command("call")
def call(
    name: str,
    args_json: str | None = typer.Option(None, "--args", help="方法参数 JSON 对象"),
    args_file: str | None = typer.Option(None, "--args-file", help="参数 JSON 文件，- 表示标准输入"),
) -> None:
    """调用一个 action；响应 JSON 写 stdout，错误 JSON 写 stderr。"""
    supplied = _load_args(args_json, args_file)
    with create_http_client() as http:
        client = MtopClient(http, os.environ.get("MTOP_COOKIE"))
        method = actions(client).get(name)
        if method is None:
            _fail(f"未知 action: {name}")
        try:
            converted = validate_arguments(method, supplied)
            result = method(**converted)
        except (ValueError, MtopError) as error:
            _fail(str(error), kind=error.__class__.__name__)
        except requests.RequestException as error:
            _fail("HTTP 请求失败", kind=error.__class__.__name__)
        if isinstance(result, MtopResponse):
            _print_json(result.to_dict())
            if not result.success:
                raise typer.Exit(code=2)
        else:
            _print_json({"success": True, "data": result})


def main(
    offer_id: str,
    cookie: str | None = typer.Option(None, envvar="MTOP_COOKIE", hide_input=True),
) -> None:
    """查询单个商品 SKU，并输出统一响应 JSON。"""
    try:
        if not offer_id.isdecimal():
            raise MtopError("商品 ID 必须是数字")
        with create_http_client() as http:
            result = MtopClient(http, cookie).product.sku.get(offer_id)
    except (requests.RequestException, MtopError) as error:
        typer.echo(f"查询失败：{error}", err=True)
        raise typer.Exit(code=1) from error

    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))


def run() -> None:
    """启动新命令组，同时保留历史的商品号快捷调用。"""
    if len(sys.argv) > 1 and sys.argv[1].isdecimal():
        typer.run(main)
    else:
        app()
