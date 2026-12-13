"""Serve explicitly approved scripts and typed workflows over stdio."""

import argparse
import asyncio
from pathlib import Path
import sqlite3
import threading

from ._jobs import IDENTIFIER
from ._workflow_job import open_jobs


async def _serve(jobs):
    from mcp.server import Server
    from mcp.server.stdio import stdio_server
    from mcp.types import Tool, ToolAnnotations

    server = Server("Praxic jobs")
    lock = asyncio.Lock()
    properties = {"job": {"type": "string", "enum": list(jobs.jobs)},
                  "request_id": {"type": "string", "pattern": f"^{IDENTIFIER}$"}}
    descriptions = {
        "list_jobs": "List approved jobs, limits and remaining attempts.",
        "plan_job": ("Inspect a workflow or run trusted script code to estimate work. "
                     "Consumes a plan. Retry with the same request_id."),
        "execute_job": "Run trusted code locally. Consumes a run. Retry with the same request_id.",
    }

    @server.list_tools()
    async def tools():
        return [
            Tool(name=name, description=description,
                 annotations=ToolAnnotations(readOnlyHint=name == "list_jobs"),
                 inputSchema={"type": "object", "additionalProperties": False,
                              "properties": {} if name == "list_jobs" else properties,
                              "required": [] if name == "list_jobs" else list(properties)})
            for name, description in descriptions.items()
        ]

    @server.call_tool()
    async def call(name, arguments):
        if name not in descriptions:
            return {"status": "invalid_request"}
        if lock.locked():
            return {"status": "busy"}
        async with lock:
            try:
                if name == "list_jobs":
                    return await asyncio.to_thread(jobs.discover)
                cancelled = threading.Event()
                try:
                    return await asyncio.to_thread(jobs.request, name, cancelled=cancelled, **arguments)
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
            except Exception:
                # Do not forward SDK exception details, paths or experiment diagnostics.
                return {"status": "service_error"}

    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True, help="trusted jobs JSON in the project root")
    parser.add_argument("--output-root", type=Path, required=True, help="exclusive local state and output directory")
    args = parser.parse_args()
    try:
        with open_jobs(args.manifest, args.output_root) as jobs:
            asyncio.run(_serve(jobs))
    except ModuleNotFoundError as exc:
        if exc.name not in {"mcp", "mcp.server"}:
            raise
        parser.error("Install praxic[agents] to use the jobs server.")
    except (OSError, ValueError, RuntimeError, OverflowError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
