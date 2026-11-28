#!/usr/bin/env python3
"""
Canvas MCP Server (faculty-core spike build)

Local stdio server for educators. Student tools, optional areas and hosted
(HTTP/Entra) mode are removed; they would re-attach through the two entry-point
hooks below ("canvas_mcp.tools" and "canvas_mcp.transports").
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Callable
from importlib.metadata import entry_points
from typing import Any

from fastmcp import FastMCP

from .core.config import get_config, validate_config
from .core.logging import log_error, log_info, log_warning
from .core.tool_policy import (
    ToolPolicyError,
    apply_tool_policy,
    policy_notice,
    resolve_tool_policy,
)
from .core.tool_results import install_tool_result_contract
from .resources import register_resources_and_prompts
from .tools import (
    register_course_tools,
    register_discovery_tools,
    register_educator_assignment_tools,
    register_educator_course_tools,
    register_educator_discussion_tools,
    register_educator_file_tools,
    register_educator_module_tools,
    register_educator_page_crud_tools,
    register_enrollment_tools,
    register_generic_tools,
    register_page_tools,
    register_rubric_tools,
    register_self_identity_tools,
    register_shared_assignment_tools,
    register_shared_content_tools,
    register_shared_discussion_tools,
    register_shared_file_tools,
    register_shared_module_tools,
)


# SPIKE HOOK 1+2: optional installs (student tools, messaging, peer review,
# hosted transport, ...) attach here instead of being imported by the core.
#   canvas_mcp.tools       -> callable(mcp, role) registering extra tools
#   canvas_mcp.transports  -> callable(mcp, args) serving a non-stdio transport
def _plugins(group: str) -> dict[str, Callable[..., Any]]:
    return {ep.name: ep.load() for ep in entry_points(group=group)}


def create_server() -> FastMCP:
    """Create and configure the Canvas MCP server."""
    config = get_config()
    return FastMCP(name=config.mcp_server_name)


def register_all_tools(mcp: FastMCP, role: str = "educator") -> None:
    """Register the educator core tools, then any installed optional tool sets."""
    log_info(f"Registering Canvas MCP tools (role: {role})...")
    install_tool_result_contract(mcp)

    register_generic_tools(mcp)
    if os.getenv("SPIKE_MINIMAL") == "1":  # generic toolset + rubric tools only
        register_rubric_tools(mcp)
        register_resources_and_prompts(mcp) if os.getenv("SPIKE_RESOURCES") == "1" else None
        return

    register_course_tools(mcp)
    register_shared_content_tools(mcp)
    register_shared_assignment_tools(mcp)
    register_shared_discussion_tools(mcp)
    register_shared_module_tools(mcp)
    register_shared_file_tools(mcp)
    register_discovery_tools(mcp)
    register_self_identity_tools(mcp)

    register_educator_assignment_tools(mcp)
    register_educator_course_tools(mcp)
    register_educator_discussion_tools(mcp)
    register_educator_module_tools(mcp)
    register_educator_file_tools(mcp)
    register_page_tools(mcp)
    register_educator_page_crud_tools(mcp)
    register_rubric_tools(mcp)
    register_enrollment_tools(mcp)  # requires teacher-scoped roster access

    for register in _plugins("canvas_mcp.tools").values():
        register(mcp, role)

    register_resources_and_prompts(mcp)

    log_info("All Canvas MCP tools registered successfully!")

async def _validate_token() -> tuple[bool, str]:
    """Validate the Canvas API token by calling /users/self.

    Returns:
        Tuple of (success, message). On success the message contains the
        authenticated user name; on failure it describes the error.
    """
    from .core.client import make_canvas_request

    try:
        response = await make_canvas_request("get", "/users/self")
        if isinstance(response, dict) and "error" in response:
            return (False, f"Token validation failed: {response['error']}")
        user_name = response.get("name", "Unknown") if isinstance(response, dict) else "Unknown"
        return (True, f"Authenticated as: {user_name}")
    except Exception as e:
        return (False, f"Token validation error: {type(e).__name__}: {e}")


def test_connection() -> bool:
    """Test the Canvas API connection."""
    log_info("Testing Canvas API connection...")

    try:
        async def test_api() -> bool:
            ok, message = await _validate_token()
            if ok:
                log_info(f"✓ API connection successful! {message}")
                return True
            else:
                log_error(message)
                return False

        return asyncio.run(test_api())

    except Exception as e:
        log_error("API test failed with exception", exc=e)
        return False

def main() -> None:
    """Main entry point for the Canvas MCP server."""
    transports = _plugins("canvas_mcp.transports")
    parser = argparse.ArgumentParser(
        description="Canvas MCP Server - AI-powered Canvas LMS integration"
    )
    parser.add_argument("--test", action="store_true",
                        help="Test Canvas API connection and exit")
    parser.add_argument("--config", action="store_true",
                        help="Show current configuration and exit")
    parser.add_argument("--transport", choices=["stdio", *transports], default="stdio",
                        help="Transport protocol (default: stdio)")
    parser.add_argument("--role", choices=["educator"], default=None,
                        help="Tool profile (this build serves the educator profile only)")

    args, _extra = parser.parse_known_args()
    is_http = args.transport != "stdio"

    config = get_config()

    if not is_http:
        # stdio mode: .env credentials are required (single-user, env-based auth)
        if not validate_config():
            log_error("Please check your .env file configuration")
            log_error("Use the env.template file as a reference")
            sys.exit(1)

    # Handle special commands
    if args.config:
        print("Canvas MCP Server Configuration:", file=sys.stderr)
        print(f"  Server Name: {config.mcp_server_name}", file=sys.stderr)
        print(f"  Transport: {args.transport}", file=sys.stderr)
        print("  Tool Profile: educator", file=sys.stderr)
        print(f"  Canvas API URL: {config.canvas_api_url}", file=sys.stderr)
        print(f"  Debug Mode: {config.debug}", file=sys.stderr)
        print(f"  API Timeout: {config.api_timeout}s", file=sys.stderr)
        print(f"  Cache TTL: {config.cache_ttl}s", file=sys.stderr)
        if config.institution_name:
            print(f"  Institution: {config.institution_name}", file=sys.stderr)
        sys.exit(0)

    if args.test:
        if test_connection():
            log_info("All tests passed!")
            sys.exit(0)
        else:
            log_error("Connection test failed!")
            sys.exit(1)

    # Initialize audit logging (before any API calls)
    from .core.audit import init_audit_logging
    init_audit_logging()

    log_info(f"Starting Canvas MCP server with API URL: {config.canvas_api_url}")

    if config.institution_name:
        log_info(f"Institution: {config.institution_name}")

    # Validate token on startup for stdio mode only
    if not is_http:
        try:
            ok, message = asyncio.run(_validate_token())
            if ok:
                log_info(f"✓ {message}")
            else:
                log_warning(
                    f"Token validation failed: {message}. "
                    "Check your CANVAS_API_TOKEN. Server will start anyway."
                )
        except Exception:
            log_warning(
                "Could not validate token on startup (network may be unavailable). "
                "Server will start anyway."
            )
        finally:
            # asyncio.run() creates and immediately closes its own event loop.
            # Any global httpx client or asyncio semaphore created during token
            # validation is now bound to that closed loop.  Reset them so they
            # are recreated fresh inside the event loop that mcp.run() starts.
            from .core import client as _client_module
            _client_module.http_client = None
            _client_module._http_client_loop_ref = None
            _client_module._request_semaphore = None
            _client_module._semaphore_loop_ref = None

    log_info("Use Ctrl+C to stop the server")

    # Create and configure server
    mcp = create_server()
    role = "educator"
    config.canvas_role = role
    log_info(f"Tool profile: {role}")

    # Which side-effect tools may exist at all (GHSA-hmr8). Resolved before
    # registering so a bad value stops startup instead of serving a guess.
    try:
        tool_policy = resolve_tool_policy(
            config.allowed_write_tools, "http" if is_http else "stdio"
        )
    except ToolPolicyError as exc:
        log_error(str(exc))
        sys.exit(1)

    register_all_tools(mcp, role=role)

    removed_tools = asyncio.run(apply_tool_policy(mcp, tool_policy))
    served = [tool.name for tool in asyncio.run(mcp.list_tools(run_middleware=False))]
    notice = policy_notice(tool_policy, served, "http" if is_http else "stdio")
    if notice:
        mcp.instructions = notice
    if tool_policy.enforced:
        log_info(
            f"Tool policy ({tool_policy.source}): removed {len(removed_tools)} "
            "side-effect tool(s) not allowed by ALLOWED_WRITE_TOOLS",
            removed=", ".join(removed_tools) or "none",
        )
    else:
        log_info(
            f"Tool policy ({tool_policy.source}): all registered tools available; "
            "set ALLOWED_WRITE_TOOLS to restrict tools that change Canvas"
        )

    try:
        if is_http:
            transports[args.transport](mcp, args)
        else:
            mcp.run()
    except KeyboardInterrupt:
        log_info("\nShutting down server...")
    except Exception as e:
        log_error("Server error", exc=e)
        sys.exit(1)
    finally:
        if not is_http:
            from .core.client import cleanup_http_client

            try:
                asyncio.run(cleanup_http_client())
            except RuntimeError:
                pass  # Event loop already closed — safe to ignore
        log_info("Server stopped")


if __name__ == "__main__":
    main()
