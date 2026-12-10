"""MCP stdio client wrapper for connecting Groq tool calls to the Kirana MCP server."""

from __future__ import annotations

import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from config import ROOT_DIR, get_db_path

ADMIN_TOOLS = frozenset(
    {
        "admin_check_inventory",
        "update_inventory_stock",
        "send_supplier_reorder_alert",
        "add_inventory_item",
        "modify_item_price",
        "delete_inventory_item",
        "restock_inventory_item",
        "adjust_inventory_stock",
        "update_order_status",
        "delete_order",
        "list_orders",
        "set_customer_discount",
        "find_customer_orders_and_invoices",
        "send_invoice_pdf",
        "get_store_analytics_summary",
        "run_admin_readonly_query",
        "khata_record_transaction",
        "khata_get_balance",
        "khata_today_summary",
        "khata_prepare_whatsapp_reminder",
    }
)


def _compact_schema(node: Any) -> Any:
    """Strip verbose Pydantic titles and flatten Nullable anyOf schemas to save LLM tokens."""
    if isinstance(node, dict):
        # Flatten Pydantic Optional[T] -> anyOf: [{...}, {"type": "null"}]
        if "anyOf" in node and isinstance(node["anyOf"], list):
            non_null = [sub for sub in node["anyOf"] if not (isinstance(sub, dict) and sub.get("type") == "null")]
            if len(non_null) == 1:
                merged = dict(non_null[0])
                if "description" in node:
                    merged["description"] = node["description"]
                return _compact_schema(merged)
        cleaned: dict[str, Any] = {}
        for k, v in node.items():
            if k in ("title", "default") and v is None:
                continue
            if k == "title":
                continue
            cleaned[k] = _compact_schema(v)
        return cleaned
    if isinstance(node, list):
        return [_compact_schema(item) for item in node]
    return node


def mcp_tools_to_groq_tools(mcp_tools: list[Any], *, is_admin: bool) -> list[dict[str, Any]]:
    """Convert MCP tool definitions into compact Groq/OpenAI function-calling schemas."""
    groq_tools: list[dict[str, Any]] = []
    for tool in mcp_tools:
        if not is_admin and tool.name in ADMIN_TOOLS:
            continue
        raw_schema = (
            getattr(tool, "input_schema", None)
            or getattr(tool, "inputSchema", None)
            or {"type": "object", "properties": {}}
        )
        schema = _compact_schema(raw_schema)
        if not is_admin and tool.name == "generate_bill":
            props = schema.get("properties")
            if isinstance(props, dict):
                props.pop("discount_pct", None)
        groq_tools.append(
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": (tool.description or "")[:300],
                    "parameters": schema,
                },
            }
        )
    return groq_tools


@asynccontextmanager
async def open_kirana_mcp_session(db_path: Path | None = None) -> AsyncIterator[ClientSession]:
    """Launch the Kirana FastMCP server over stdio and yield an initialized ClientSession."""
    server_script = ROOT_DIR / "mcp_server" / "server.py"
    env = dict(os.environ)
    resolved_db = db_path or get_db_path()
    env["KIRANA_DB_PATH"] = str(resolved_db)

    params = StdioServerParameters(
        command=sys.executable,
        args=[str(server_script)],
        env=env,
        cwd=str(ROOT_DIR),
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            yield session


def extract_tool_result_text(result: Any) -> str:
    """Extract text/JSON string from an MCP CallToolResult."""
    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "structuredContent", None)
    if structured is not None:
        return json.dumps(structured, ensure_ascii=False)
    parts: list[str] = []
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(text)
    return "\n".join(parts) if parts else json.dumps({"ok": True})
