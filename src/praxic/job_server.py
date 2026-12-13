"""Serve explicitly approved scripts and typed workflows over stdio."""

import argparse
import asyncio
from contextlib import suppress
from pathlib import Path
import sqlite3
import threading

from ._jobs import IDENTIFIER
from ._workflow_job import open_jobs


async def _call(jobs, lock, name, arguments):
    from anyio import CancelScope

    if lock.locked():
        return {"status": "busy"}
    async with lock:
        cancelled = threading.Event()

        def work():
            try:
                if name == "list_jobs":
                    return jobs.discover()
                return jobs.request(name, cancelled=cancelled, **arguments)
            except Exception:
                # Do not forward SDK exception details, paths or experiment diagnostics.
                return {"status": "service_error"}

        worker = asyncio.get_running_loop().run_in_executor(None, work)
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled.set()
            # MCP cancels an AnyIO scope. Also tolerate repeated Task.cancel()
            # while the thread stops process groups and commits the result.
            with CancelScope(shield=True):
                while not worker.done():
                    with suppress(asyncio.CancelledError):
                        await asyncio.shield(worker)
            raise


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
        return await _call(jobs, lock, name, arguments)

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
