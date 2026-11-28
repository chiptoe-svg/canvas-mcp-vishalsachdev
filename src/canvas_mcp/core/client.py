"""HTTP client and Canvas API utilities."""

import asyncio
import re
import weakref
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from typing import Any, Final, Literal, cast
from urllib.parse import urlencode

import httpx

from .credentials import get_request_credentials, is_http_request_active
from .logging import log_debug, log_error, log_warning, sanitize_url
from .write_outcome import NO_WRITE_STATUSES, RequestFailure, WriteOutcome

# Rate limit retry configuration
MAX_RETRIES = 3
INITIAL_BACKOFF_SECONDS = 2

# Default number of results per page for paginated requests
DEFAULT_PAGE_SIZE = 100
# Fail explicitly rather than looping forever on a broken pagination chain.
MAX_PAGINATION_PAGES = 10000
API_ROOT_REST: Final = "rest"
API_ROOT_QUIZ: Final = "quiz"
API_ROOT_GRAPHQL: Final = "graphql"


def _canvas_auth_headers(api_token: str) -> dict[str, str]:
    """Build the standard Canvas auth + User-Agent headers for a token."""
    from .. import __version__

    return {
        "Authorization": f"Bearer {api_token}",
        "User-Agent": f"canvas-mcp/{__version__} (https://github.com/vishalsachdev/canvas-mcp)",
    }

def _resolve_canvas_api_root(base_api_url: str, api_root: Literal["rest", "quiz", "graphql"]) -> str:
    """Resolve a configured ``…/api/v<N>`` base URL to a selected Canvas API root.

    ``rest`` keeps the configured URL unchanged. ``quiz`` rewrites only the
    trailing API version segment to ``/api/quiz/v1`` while preserving any
    institution prefix (e.g. ``/lms``). ``graphql`` rewrites it to ``/api``, so
    the endpoint ``/graphql`` reaches Canvas's GraphQL API at ``/api/graphql``. This is an explicit call-site opt-in;
    endpoint strings never select a base path implicitly.
    """
    if api_root == API_ROOT_REST:
        return base_api_url

    match = re.search(r"/api/v\d+$", base_api_url)
    if not match:
        raise ValueError(
            f"Invalid Canvas API base URL for {api_root} root resolution: expected trailing /api/v<N>"
        )

    if api_root == API_ROOT_GRAPHQL:
        return f"{base_api_url[:match.start()]}/api"
    return f"{base_api_url[:match.start()]}/api/quiz/v1"


# HTTP client will be initialized with configuration
http_client: httpx.AsyncClient | None = None
_http_client_loop_ref: "weakref.ref[asyncio.AbstractEventLoop] | None" = None  # weakref to the loop that owns http_client

# Concurrency limiter for outbound Canvas API calls
_request_semaphore: asyncio.Semaphore | None = None
_semaphore_loop_ref: "weakref.ref[asyncio.AbstractEventLoop] | None" = None  # weakref to the loop that owns _request_semaphore


def _get_request_semaphore() -> asyncio.Semaphore:
    """Get or create the concurrency semaphore from config.

    Recreates the semaphore when the running event loop has changed (e.g. after
    asyncio.run() closes one loop and mcp.run() starts a new one) to avoid
    "Event loop is closed" errors on asyncio synchronization primitives.

    A weakref to the creating loop is stored so that when the old loop is
    garbage-collected (as asyncio.run() does), the weakref goes dead and we
    detect the loop change reliably without relying on object id() reuse.
    """
    global _request_semaphore, _semaphore_loop_ref
    try:
        current_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    stored_loop = _semaphore_loop_ref() if _semaphore_loop_ref is not None else None

    if _request_semaphore is not None and current_loop is not None and stored_loop is not current_loop:
        _request_semaphore = None
        _semaphore_loop_ref = None

    if _request_semaphore is None:
        from .config import get_config
        _request_semaphore = asyncio.Semaphore(get_config().max_concurrent_requests)
        _semaphore_loop_ref = weakref.ref(current_loop) if current_loop is not None else None
    return _request_semaphore


# SPIKE HOOK 3: response filters. The anonymization optional install would append
# callable(result, endpoint) -> result here; the core applies them once per logical
# response (single request, or the complete paginated set).
RESPONSE_FILTERS: list[Callable[[Any, str], Any]] = []


def _apply_response_filters(result: Any, endpoint: str) -> Any:
    for response_filter in RESPONSE_FILTERS:
        result = response_filter(result, endpoint)
    return result



def _get_http_client() -> httpx.AsyncClient:
    """Get or create the HTTP client with current configuration.

    Recreates the client when the running event loop has changed (e.g. after
    asyncio.run() closes one loop and mcp.run() starts a new one).  The stale
    client's internal anyio/asyncio connection-pool primitives are tied to the
    closed loop and will raise "Event loop is closed" on the first use.

    A weakref to the creating loop is stored so that when the old loop is
    garbage-collected (as asyncio.run() does), the weakref goes dead and we
    detect the loop change reliably without relying on object id() reuse.
    """
    global http_client, _http_client_loop_ref
    try:
        current_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    stored_loop = _http_client_loop_ref() if _http_client_loop_ref is not None else None

    if http_client is not None and (
        http_client.is_closed
        or (current_loop is not None and stored_loop is not current_loop)
    ):
        http_client = None
        _http_client_loop_ref = None

    if http_client is None:
        from .config import get_config
        config = get_config()
        http_client = httpx.AsyncClient(
            headers=_canvas_auth_headers(config.canvas_api_token),
            timeout=config.api_timeout
        )
        _http_client_loop_ref = weakref.ref(current_loop) if current_loop is not None else None
    return http_client


async def cleanup_http_client() -> None:
    """Close the HTTP client and release resources."""
    global http_client, _http_client_loop_ref
    client = http_client
    http_client = None
    _http_client_loop_ref = None
    if client is not None:
        await client.aclose()


@asynccontextmanager
async def canvas_authenticated_client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield a Canvas-authenticated httpx client for the current context.

    Resolution, fail-closed:
    - Per-request credentials present (HTTP mode) -> a fresh client with the
      caller's token.
    - No per-request credentials but an HTTP request is active -> raise
      PermissionError (never fall back to the server's own token).
    - Otherwise (stdio mode) -> the shared global client (env-based token).
    """
    from .config import get_config

    req_creds = get_request_credentials()
    if req_creds:
        config = get_config()
        async with httpx.AsyncClient(
            headers=_canvas_auth_headers(req_creds.api_token),
            timeout=config.api_timeout,
        ) as client:
            yield client
        return

    if is_http_request_active():
        raise PermissionError("Canvas token required for HTTP request")

    yield _get_http_client()


def is_canvas_origin(url: str | httpx.URL) -> bool:
    """Whether a file URL shares the caller's Canvas scheme, host and port."""
    from .config import get_config

    credentials = get_request_credentials()
    base_url = credentials.api_url if credentials else get_config().canvas_api_url
    try:
        target = httpx.URL(url)
        base = httpx.URL(base_url)
    except (httpx.InvalidURL, TypeError):
        return False
    return (
        target.scheme in ("http", "https")
        and bool(target.host)
        and (target.scheme, target.host, target.port)
        == (base.scheme, base.host, base.port)
    )


@asynccontextmanager
async def canvas_file_download_client() -> AsyncIterator[httpx.AsyncClient]:
    """Scope download credentials before every request, including redirects.

    Storage URLs use their own signed parameters. Once a chain leaves Canvas,
    never reattach the token, even if storage redirects back to Canvas.
    """
    from .config import get_config

    left_canvas = False

    async def scope_credentials(request: httpx.Request) -> None:
        nonlocal left_canvas
        if not is_canvas_origin(request.url):
            left_canvas = True
        if left_canvas:
            request.headers.pop("Authorization", None)

    # Preserve the shared resolver's hosted missing-token refusal and caller
    # isolation, but give each download its own headers, hooks and cookie jar.
    async with canvas_authenticated_client() as authenticated:
        async with httpx.AsyncClient(
            headers={
                name: authenticated.headers[name]
                for name in ("Authorization", "User-Agent")
            },
            timeout=get_config().api_timeout,
            event_hooks={"request": [scope_credentials]},
        ) as client:
            yield client


async def make_canvas_request(
    method: str,
    endpoint: str,
    params: dict[str, Any] | None = None,
    data: dict[str, Any] | list[tuple[str, Any]] | None = None,
    use_form_data: bool = False,
    skip_anonymization: bool = False,
    files: dict[str, tuple[str, bytes, str]] | None = None,
    api_root: Literal["rest", "quiz", "graphql"] = API_ROOT_REST,
    _pagination: dict[str, str | None] | None = None,
) -> Any:
    """Make a request to the Canvas API with proper error handling.

    Automatically retries on rate limit errors (429) with exponential backoff.

    Args:
        method: HTTP method (get, post, put, delete)
        endpoint: Canvas API endpoint
        params: Query parameters
        data: Request body data
        use_form_data: Use form data instead of JSON
        skip_anonymization: Skip anonymization (used by paginated fetchers)
        files: Dictionary of file objects for multipart form uploads
        api_root: Which Canvas API root to call ("rest" => /api/v<N>, "quiz" => /api/quiz/v1, "graphql" => /api)
    """

    from .audit import log_data_access
    from .config import get_config

    config = get_config()

    # Check for per-request credentials (HTTP transport mode)
    req_creds = get_request_credentials()

    # Ensure the endpoint starts with a slash
    if not endpoint.startswith('/'):
        endpoint = f"/{endpoint}"

    # Endpoints are built by f-string interpolation of caller-supplied identifiers
    # (".../assignments/{assignment_id}/submissions/self"). A '?' or '#' inside an
    # identifier ends the path early and demotes everything after it to the query
    # or fragment, so a value like "123/submissions/456?" silently retargets a
    # hard-coded self-scoped route at another user's record. Every caller passes
    # query parameters via `params=`, so a delimiter in the path is always
    # smuggling, never a legitimate call.
    bad_delimiter = next((c for c in ("?", "#") if c in endpoint), None)
    if bad_delimiter is not None:
        log_warning(
            "Blocked Canvas API request with a delimiter in the endpoint path",
            endpoint=sanitize_url(endpoint),
        )
        return RequestFailure(f"Invalid endpoint: '{bad_delimiter}' is not allowed in a request path", WriteOutcome.NOT_DISPATCHED)
    if any(seg == ".." for seg in endpoint.split("/")):
        log_warning(
            "Blocked Canvas API request with a traversal segment in the endpoint path",
            endpoint=sanitize_url(endpoint),
        )
        return RequestFailure("Invalid endpoint: '..' is not allowed in a request path", WriteOutcome.NOT_DISPATCHED)

    if api_root not in (API_ROOT_REST, API_ROOT_QUIZ, API_ROOT_GRAPHQL):
        return {"error": f"Unsupported api_root: {api_root}"}

    if req_creds:
        # Per-request client with user's credentials (HTTP mode)
        client = httpx.AsyncClient(
            headers=_canvas_auth_headers(req_creds.api_token),
            timeout=config.api_timeout,
        )
        try:
            base_url = _resolve_canvas_api_root(req_creds.api_url.rstrip('/'), api_root)
        except ValueError as exc:
            await client.aclose()
            return {"error": str(exc)}
        url = f"{base_url}{endpoint}"
        _close_client = True
    elif is_http_request_active():
        # HTTP request without a per-request token: fail closed. Never fall
        # back to the server's own credentials (would mis-attribute actions).
        log_warning(
            "Blocked Canvas API request without per-request Canvas token",
            endpoint=sanitize_url(endpoint),
        )
        return {"error": "Canvas token required for HTTP request"}
    else:
        # Shared client is selected immediately before dispatch (stdio mode).
        try:
            base_url = _resolve_canvas_api_root(config.canvas_api_url.rstrip('/'), api_root)
        except ValueError as exc:
            return {"error": str(exc)}
        url = f"{base_url}{endpoint}"
        _close_client = False

    # Own the client before awaiting the semaphore: cancellation while queued
    # must close request-local clients too.
    try:
        if _pagination is not None and _pagination.get("url"):
            # Canvas next links are opaque. Preserve their exact query while
            # refusing to forward credentials to another origin or endpoint.
            try:
                target = httpx.URL(cast(str, _pagination["url"]))
            except httpx.InvalidURL:
                return {"error": "Invalid pagination link"}
            expected = httpx.URL(url)
            if target.copy_with(query=None) != expected.copy_with(query=None):
                return {"error": "Invalid pagination link: origin or endpoint changed"}
            url = str(target)
            params = None
        semaphore = _get_request_semaphore()
        async with semaphore:
            for attempt in range(MAX_RETRIES + 1):
                try:
                    # A semaphore wait or 429 backoff may span a cleanup.
                    # Select the shared client at dispatch, not before waiting.
                    if not _close_client:
                        client = _get_http_client()
                    # Log the request for debugging (if enabled)
                    if config.log_api_requests:
                        retry_info = f" (retry {attempt}/{MAX_RETRIES})" if attempt > 0 else ""
                        log_debug(f"Making {method.upper()} request to {sanitize_url(url)}{retry_info}")

                    if method.lower() == "get":
                        response = await client.get(url, params=params)
                    elif method.lower() == "post":
                        if files:
                            # File uploads always pass dict form fields, never
                            # the list-of-tuples encoding.
                            response = await client.post(
                                url,
                                data=cast("dict[str, Any] | None", data),
                                files=files,
                            )
                        elif use_form_data:
                            # Handle list of tuples separately to work around httpx async bug
                            # with duplicate keys (e.g., module[prerequisite_module_ids][])
                            if isinstance(data, list):
                                encoded = urlencode(data)
                                response = await client.post(
                                    url,
                                    content=encoded,
                                    headers={"Content-Type": "application/x-www-form-urlencoded"}
                                )
                            else:
                                response = await client.post(url, data=data)
                        else:
                            response = await client.post(url, json=data)
                    elif method.lower() == "put":
                        if use_form_data:
                            # Handle list of tuples separately to work around httpx async bug
                            if isinstance(data, list):
                                encoded = urlencode(data)
                                response = await client.put(
                                    url,
                                    content=encoded,
                                    headers={"Content-Type": "application/x-www-form-urlencoded"}
                                )
                            else:
                                response = await client.put(url, data=data)
                        else:
                            response = await client.put(url, json=data)
                    elif method.lower() == "delete":
                        response = await client.delete(url, params=params)
                    else:
                        return {"error": f"Unsupported method: {method}"}

                    response.raise_for_status()
                    result = response.json()
                    if _pagination is not None:
                        _pagination["current"] = str(response.request.url)
                        _pagination["next"] = response.links.get("next", {}).get("url")

                    if not skip_anonymization:
                        result = _apply_response_filters(result, endpoint)

                    # Audit: log successful data access
                    log_data_access(method, endpoint, "success")

                    return result

                except httpx.HTTPStatusError as e:
                    # Handle rate limiting with exponential backoff
                    if e.response.status_code == 429 and attempt < MAX_RETRIES:
                        # Check for Retry-After header
                        retry_after = e.response.headers.get('Retry-After')
                        if retry_after:
                            try:
                                wait_time = int(retry_after)
                            except ValueError:
                                wait_time = INITIAL_BACKOFF_SECONDS * (2 ** attempt)
                        else:
                            wait_time = INITIAL_BACKOFF_SECONDS * (2 ** attempt)

                        log_warning(f"Rate limited (429). Retrying in {wait_time}s...", attempt=attempt + 1, max_retries=MAX_RETRIES)
                        await asyncio.sleep(wait_time)
                        continue

                    # Not a rate limit error or out of retries - format and return error
                    error_message = f"HTTP error: {e.response.status_code}"
                    try:
                        error_details = e.response.json()
                        error_message += f", Details: {error_details}"
                    except ValueError:
                        error_details = e.response.text
                        error_message += f", Text: {error_details}"

                    log_error(f"API error on {sanitize_url(endpoint)}", status_code=e.response.status_code)

                    # Audit: log HTTP error (status code only — response body may contain PII)
                    log_data_access(method, endpoint, "error", f"HTTP {e.response.status_code}")

                    outcome = (WriteOutcome.REJECTED if e.response.status_code in NO_WRITE_STATUSES
                               else WriteOutcome.MAY_HAVE_WRITTEN)
                    return RequestFailure(error_message, outcome)

                except Exception as e:
                    log_error(f"Request failed for {sanitize_url(endpoint)}", error_type=type(e).__name__)

                    # Audit: log request exception (type only — message may contain PII)
                    log_data_access(method, endpoint, "error", type(e).__name__)

                    return RequestFailure(f"Request failed: {str(e)}", WriteOutcome.MAY_HAVE_WRITTEN)

            # Should never reach here, but just in case
            return {"error": "Max retries exceeded"}
    finally:
        if _close_client:
            await client.aclose()


async def upload_file_to_storage(
    upload_url: str,
    upload_params: dict[str, Any],
    file_path: str,
    filename: str,
    content_type: str
) -> dict[str, Any]:
    """Upload a file to Canvas storage URL (step 2 of 3-step upload process).

    This function handles the multipart file upload to S3/Instructure storage.
    It's called after requesting an upload URL from the Canvas API.

    Args:
        upload_url: The pre-signed upload URL from Canvas API
        upload_params: Additional parameters required by the storage (from Canvas API)
        file_path: Local filesystem path to the file
        filename: Name to use for the uploaded file
        content_type: MIME type of the file

    Returns:
        Response from the storage service, typically containing file confirmation
        or redirect location

    Note:
        This posts to external storage (S3/Instructure), not the Canvas API.
        The response handling differs from regular Canvas API calls.
    """
    from .config import get_config

    config = get_config()

    # Create a separate client for external uploads (no auth header needed)
    async with httpx.AsyncClient(timeout=config.api_timeout) as client:
        try:
            # Read the file content
            with open(file_path, 'rb') as f:
                file_content = f.read()

            # Build multipart form data
            # upload_params contains required fields like 'key', 'Policy', 'Signature', etc.
            files = {
                'file': (filename, file_content, content_type)
            }

            # Log for debugging
            if config.log_api_requests:
                log_debug(f"Uploading file to storage: {sanitize_url(upload_url)}", filename=filename, content_type=content_type, size=len(file_content))

            # Make the upload request
            # Note: follow_redirects=False because Canvas may return a 3xx with file info
            response = await client.post(
                upload_url,
                data=upload_params,
                files=files,
                follow_redirects=False
            )

            # Canvas storage upload can return:
            # - 200/201 with JSON body containing file info
            # - 301/302/303 redirect to Canvas API with file info
            if response.status_code in (200, 201):
                # Direct success response
                try:
                    body: dict[str, Any] = response.json()
                    return body
                except ValueError:
                    # Some storage backends return empty success
                    return {"success": True, "status_code": response.status_code}

            elif response.status_code in (301, 302, 303):
                # Redirect - follow it to get file info from Canvas
                redirect_url = response.headers.get('Location')
                if redirect_url:
                    # Storage chooses Location; only Canvas may get the token.
                    confirm_url = response.url.join(redirect_url)
                    if not is_canvas_origin(confirm_url):
                        return {"error": (
                            "Upload confirmation redirected outside Canvas and was not followed. "
                            "The file may have reached storage without being confirmed."
                        )}
                    try:
                        async with canvas_authenticated_client() as canvas_client:
                            confirm_response = await canvas_client.get(
                                confirm_url, follow_redirects=False
                            )
                            confirm_response.raise_for_status()
                            confirmed: dict[str, Any] = confirm_response.json()
                            return confirmed
                    except PermissionError as e:
                        return {"error": str(e)}
                else:
                    return {"error": "Redirect without Location header"}

            else:
                # Unexpected status
                error_text = response.text
                return {
                    "error": f"Storage upload failed with status {response.status_code}",
                    "details": error_text
                }

        except FileNotFoundError:
            return {"error": f"File not found: {file_path}"}
        except PermissionError:
            return {"error": f"Permission denied reading file: {file_path}"}
        except httpx.TimeoutException:
            return {"error": "Upload timed out"}
        except Exception as e:
            return {"error": f"Upload failed: {str(e)}"}


async def fetch_all_paginated_results(
    endpoint: str,
    params: dict[str, Any] | None = None,
    skip_anonymization: bool = False,
    api_root: Literal["rest", "quiz", "graphql"] = API_ROOT_REST,
) -> Any:
    """Fetch all results from a paginated Canvas API endpoint.

    Handles pagination automatically and applies anonymization once to the complete dataset
    to ensure consistent anonymization across all pages.

    Args:
        endpoint: Canvas API endpoint.
        params: Query parameters.
        skip_anonymization: Return the raw records. Reserved for the one caller
            whose whole purpose is to see real identities — the local
            pseudonym-map export. Anonymizing that fetch maps pseudonyms to
            pseudonyms, which is not a privacy win, just a broken tool.
        api_root: Which Canvas API root to call ("rest" => /api/v<N>,
            "quiz" => /api/quiz/v1). Only the base URL changes; the
            anonymization gate keys off ``endpoint``, so an alternate root
            cannot route around it. Paginated quiz-root callers must use this
            rather than looping over ``make_canvas_request`` themselves, or they
            lose the single-anonymization-pass-over-the-complete-dataset
            property this function exists to provide.
    """
    # Each caller owns its query and cursor, even if callers share input params.
    current_params = deepcopy(params) if params is not None else {}
    current_params.setdefault("per_page", DEFAULT_PAGE_SIZE)
    current_params["page"] = 1
    pagination: dict[str, str | None] = {}
    seen: set[str] = set()
    all_results: list[Any] = []

    for _ in range(MAX_PAGINATION_PAGES):
        response = await make_canvas_request(
            "get", endpoint, params=current_params, skip_anonymization=True,
            api_root=api_root, _pagination=pagination,
        )
        if isinstance(response, dict) and "error" in response:
            return response
        if not isinstance(response, list):
            return {"error": "Invalid paginated response: expected a list"}
        all_results.extend(response)
        current = pagination.get("current")
        if current is not None:
            seen.add(str(httpx.URL(current)))
        next_url = pagination.get("next")
        if not next_url:
            break
        try:
            next_identity = str(httpx.URL(next_url))
        except httpx.InvalidURL:
            return {"error": "Invalid pagination link"}
        if next_identity in seen:
            return {"error": "Pagination cycle detected; no partial result returned"}
        pagination["url"] = next_url
        current_params = {}  # The opaque next URL contains the complete query.
    else:
        return {"error": f"Pagination exceeded {MAX_PAGINATION_PAGES} pages; no partial result returned"}

    if not skip_anonymization:
        all_results = _apply_response_filters(all_results, endpoint)

    return all_results
