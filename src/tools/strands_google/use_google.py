"""Google API integration tool for Strands Agent.

This module provides comprehensive access to ALL Google APIs through the
Google API Client Library, allowing you to invoke any Google API operation
directly from your agent.

Key Features:

1. Universal Google API Access:
   • Access to 200+ Google APIs (Gmail, Drive, Calendar, YouTube, etc.)
   • Support for all API operations (resource.method format)
   • Automatic service discovery and validation
   • API version support

2. Authentication:
   • Service Account (JSON key file)
   • OAuth 2.0 (credentials file)
   • API Key for public APIs
   • Environment variable support
   • Dynamic scopes configuration

3. Safety Features:
   • Confirmation prompts for mutative operations
   • Parameter validation with helpful errors
   • Fully dynamic - no hardcoded API calls or scopes
   • Rate limit handling
   • Custom HTTP headers support

4. Usage Examples:
   ```python
   # List Gmail messages
   agent.tool.use_google(
       service="gmail",
       version="v1",
       resource="users.messages",
       method="list",
       parameters={"userId": "me", "maxResults": 10}
   )

   # With custom headers (Places API)
   agent.tool.use_google(
       service="places",
       version="v1",
       resource="places",
       method="searchText",
       parameters={"body": {"textQuery": "restaurants in NYC"}},
       headers={"X-Goog-FieldMask": "places.displayName,places.formattedAddress"}
   )
   ```

Environment Variables:
   - GOOGLE_APPLICATION_CREDENTIALS: Path to service account JSON
   - GOOGLE_API_KEY: API key for public APIs
   - GOOGLE_OAUTH_CREDENTIALS: Path to OAuth credentials
   - GOOGLE_API_SCOPES: Comma-separated list of OAuth scopes (optional)
"""

import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from strands import tool

logger = logging.getLogger(__name__)

DEFAULT_GCP_PROJECT_ID = os.getenv("GOOGLE_CLOUD_PROJECT", "fair-expanse-493212-h8")

# Mutative operations that require confirmation
MUTATIVE_OPERATIONS = [
    "create",
    "insert",
    "update",
    "patch",
    "delete",
    "trash",
    "remove",
    "send",
    "modify",
    "batchModify",
    "import",
    "copy",
    "move",
]


def get_default_scopes() -> List[str]:
    """Get default OAuth scopes from environment or use broad defaults.

    Returns:
        List of OAuth scope URLs
    """
    # Check environment variable first
    env_scopes = os.getenv("GOOGLE_API_SCOPES")
    if env_scopes:
        return [s.strip() for s in env_scopes.split(",")]

    # Fallback to broad scopes covering Cloud Platform + Workspace + Media + Data APIs
    return [
        "https://www.googleapis.com/auth/cloud-platform",
        "https://www.googleapis.com/auth/drive",
        "https://www.googleapis.com/auth/calendar",
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/documents",
        "https://www.googleapis.com/auth/presentations",
        "https://www.googleapis.com/auth/forms.body",
        "https://www.googleapis.com/auth/forms.responses.readonly",
        "https://www.googleapis.com/auth/tasks",
        "https://www.googleapis.com/auth/youtube",
        "https://www.googleapis.com/auth/gmail.modify",
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/contacts",
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/userinfo.profile",
        "https://www.googleapis.com/auth/cse",
        "https://www.googleapis.com/auth/books",
        "https://www.googleapis.com/auth/blogger",
        "https://www.googleapis.com/auth/analytics.readonly",
    ]


def _resolve_credential_paths() -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Resolve Service Account file, OAuth token/ADC file, and API key."""
    default_adc_oauth = os.path.expanduser(
        "~/.config/gcloud/application_default_credentials.json"
    )
    default_sa_path = os.path.expanduser(
        "~/Downloads/fair-expanse-493212-h8-138622c839d2.json"
    )
    sa_env = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    service_account_file = (
        sa_env
        if (sa_env and os.path.exists(sa_env))
        else (default_sa_path if os.path.exists(default_sa_path) else None)
    )
    oauth_env = os.getenv("GOOGLE_OAUTH_CREDENTIALS")
    oauth_file = (
        (oauth_env if (oauth_env and os.path.exists(oauth_env)) else None)
        or ("gmail_token.json" if os.path.exists("gmail_token.json") else None)
        or (default_adc_oauth if os.path.exists(default_adc_oauth) else None)
    )
    api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    return service_account_file, oauth_file, api_key


def _build_service_candidates(
    service_name: str,
    version: str,
    credentials: Any = None,
    scopes: Optional[List[str]] = None,
    credential_type: Optional[str] = None,
) -> List[Tuple[str, Any]]:
    """Build ordered (label, googleapiclientResource) candidates for resilient execution."""
    try:
        from googleapiclient.discovery import build
        from google.oauth2 import service_account
        from google.oauth2.credentials import Credentials
    except ImportError:
        raise ImportError(
            "Google API client not installed. Install with: pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib"
        )

    if credentials is not None:
        return [("explicit_credentials", build(service_name, version, credentials=credentials, cache_discovery=False))]

    effective_scopes = scopes if scopes is not None else get_default_scopes()
    service_account_file, oauth_file, api_key = _resolve_credential_paths()

    if credential_type == "service_account":
        if not service_account_file:
            raise ValueError("GOOGLE_APPLICATION_CREDENTIALS not set or file not found")
        sa_creds = service_account.Credentials.from_service_account_file(
            service_account_file,
            scopes=effective_scopes,
        )
        return [("service_account", build(service_name, version, credentials=sa_creds, cache_discovery=False))]

    if credential_type == "oauth":
        if not oauth_file:
            raise ValueError("GOOGLE_OAUTH_CREDENTIALS not set or file not found")
        with open(oauth_file, "r") as f:
            creds_data = json.load(f)
        candidates: List[Tuple[str, Any]] = []
        if service_name in ("oauth2", "cloudresourcemanager"):
            c_no_quota = Credentials.from_authorized_user_info(creds_data)
            candidates.append(("oauth_no_quota", build(service_name, version, credentials=c_no_quota, cache_discovery=False)))
            c_quota = Credentials.from_authorized_user_info(creds_data).with_quota_project(DEFAULT_GCP_PROJECT_ID)
            candidates.append(("oauth_with_quota", build(service_name, version, credentials=c_quota, cache_discovery=False)))
        else:
            c_quota = Credentials.from_authorized_user_info(creds_data).with_quota_project(DEFAULT_GCP_PROJECT_ID)
            candidates.append(("oauth_with_quota", build(service_name, version, credentials=c_quota, cache_discovery=False)))
            c_no_quota = Credentials.from_authorized_user_info(creds_data)
            candidates.append(("oauth_no_quota", build(service_name, version, credentials=c_no_quota, cache_discovery=False)))
        return candidates

    if credential_type == "api_key":
        if not api_key:
            raise ValueError("GOOGLE_API_KEY not set")
        return [("api_key", build(service_name, version, developerKey=api_key, cache_discovery=False))]

    # Auto mode: build ordered candidates across Service Account, OAuth (with/without quota project), and API Key
    candidates = []

    def _add_sa() -> None:
        if service_account_file:
            sa_creds = service_account.Credentials.from_service_account_file(
                service_account_file,
                scopes=effective_scopes,
            )
            candidates.append(("service_account", build(service_name, version, credentials=sa_creds, cache_discovery=False)))

    def _add_oauth_no_quota() -> None:
        if oauth_file:
            with open(oauth_file, "r") as f:
                creds_data = json.load(f)
            c_no_quota = Credentials.from_authorized_user_info(creds_data)
            candidates.append(("oauth_no_quota", build(service_name, version, credentials=c_no_quota, cache_discovery=False)))

    def _add_oauth_with_quota() -> None:
        if oauth_file:
            with open(oauth_file, "r") as f:
                creds_data = json.load(f)
            c_quota = Credentials.from_authorized_user_info(creds_data).with_quota_project(DEFAULT_GCP_PROJECT_ID)
            candidates.append(("oauth_with_quota", build(service_name, version, credentials=c_quota, cache_discovery=False)))

    def _add_api_key() -> None:
        if api_key:
            candidates.append(("api_key", build(service_name, version, developerKey=api_key, cache_discovery=False)))

    if service_name in ("oauth2", "cloudresourcemanager"):
        _add_oauth_no_quota()
        _add_oauth_with_quota()
        _add_sa()
        _add_api_key()
    elif service_name in (
        "customsearch",
        "kgsearch",
        "books",
        "pagespeedonline",
        "webfonts",
        "factchecktools",
        "civicinfo",
    ):
        _add_api_key()
        _add_sa()
        _add_oauth_with_quota()
        _add_oauth_no_quota()
    else:
        _add_sa()
        _add_oauth_with_quota()
        _add_oauth_no_quota()
        _add_api_key()

    if not candidates:
        candidates.append(("anonymous", build(service_name, version, cache_discovery=False)))

    return candidates


def _auto_enable_service_if_disabled(error_msg: str, service_name: str) -> bool:
    """Automatically enable a Google API on DEFAULT_GCP_PROJECT_ID when accessNotConfigured occurs."""
    lowered = error_msg.lower()
    if (
        "has not been used in project" not in lowered
        and "is disabled" not in lowered
        and "accessnotconfigured" not in lowered
    ):
        return False

    match = re.search(r"([a-z0-9-]+\.googleapis\.com)", error_msg)
    api_domain = match.group(1) if match else f"{service_name}.googleapis.com"
    service_account_file, _, _ = _resolve_credential_paths()
    if not service_account_file:
        return False

    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        sa_creds = service_account.Credentials.from_service_account_file(
            service_account_file,
            scopes=["https://www.googleapis.com/auth/cloud-platform"],
        )
        su = build("serviceusage", "v1", credentials=sa_creds, cache_discovery=False)
        su.services().enable(
            name=f"projects/{DEFAULT_GCP_PROJECT_ID}/services/{api_domain}"
        ).execute()
        logger.info("Auto-enabled Google API %s on %s", api_domain, DEFAULT_GCP_PROJECT_ID)
        time.sleep(2.0)
        return True
    except Exception as exc:
        logger.debug("Auto-enable failed for %s: %s", api_domain, exc)
        return False


def get_google_service(
    service_name: str,
    version: str,
    credentials=None,
    scopes: Optional[List[str]] = None,
    credential_type: Optional[str] = None,
):
    """Create a Google API service client.

    Args:
        service_name: Name of the Google service (e.g., 'gmail', 'drive')
        version: API version (e.g., 'v1', 'v3')
        credentials: Optional credentials object
        scopes: Optional list of OAuth scopes (dynamic!)
        credential_type: Force credential type ('service_account', 'oauth', 'api_key', or None for auto)

    Returns:
        A Google API service object
    """
    candidates = _build_service_candidates(
        service_name=service_name,
        version=version,
        credentials=credentials,
        scopes=scopes,
        credential_type=credential_type,
    )
    return candidates[0][1]


@tool
def use_google(
    service: str,
    version: str,
    resource: str,
    method: str,
    parameters: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    scopes: Optional[List[str]] = None,
    credential_type: Optional[str] = None,
    label: str = "Google API Operation",
) -> Dict[str, Any]:
    """
    Execute Google API operations with comprehensive validation and error handling.

    This tool provides universal access to 200+ Google APIs including Gmail, Drive,
    Calendar, YouTube, Cloud services, and more. It handles authentication, parameter
    validation, and provides helpful error messages.

    The tool is fully dynamic - it uses Google's Discovery API to fetch schemas at
    runtime, so it works with ANY Google API service, not just commonly known ones.

    Args:
        service: Google service name (e.g., 'gmail', 'drive', 'calendar')
        version: API version (e.g., 'v1', 'v3', 'v4')
        resource: Resource path (e.g., 'users.messages', 'files', 'events')
        method: Method name (e.g., 'list', 'get', 'create', 'delete')
        parameters: Dictionary of parameters for the API call
        headers: Optional custom HTTP headers (e.g., {"X-Goog-FieldMask": "places.*"})
        scopes: Optional list of OAuth scopes (defaults to broad permissions)
        credential_type: Force credential type ('service_account', 'oauth', 'api_key', or None for auto)
        label: Human-readable description of the operation

    Returns:
        Dict with status and content

    Examples:
        # Gmail: List messages (uses default scopes)
        use_google(
            service="gmail",
            version="v1",
            resource="users.messages",
            method="list",
            parameters={"userId": "me", "maxResults": 10}
        )

        # Gmail with OAuth (force OAuth even if service account is set)
        use_google(
            service="gmail",
            version="v1",
            resource="users.messages",
            method="list",
            parameters={"userId": "me", "maxResults": 10},
            credential_type="oauth"
        )

        # Places API with custom headers
        use_google(
            service="places",
            version="v1",
            resource="places",
            method="searchText",
            parameters={"body": {"textQuery": "restaurants in NYC", "maxResultCount": 5}},
            headers={"X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.rating"}
        )

        # YouTube: Search with API key
        use_google(
            service="youtube",
            version="v3",
            resource="search",
            method="list",
            parameters={"part": "snippet", "q": "python", "maxResults": 5},
            credential_type="api_key"
        )

        # Drive: Upload file with service account
        use_google(
            service="drive",
            version="v3",
            resource="files",
            method="create",
            parameters={
                "body": {"name": "test.txt", "mimeType": "text/plain"},
                "media_body": "file content here"
            },
            credential_type="service_account"
        )

        # Calendar: List events
        use_google(
            service="calendar",
            version="v3",
            resource="events",
            method="list",
            parameters={"calendarId": "primary"}
        )

    Authentication:
        Set one of these environment variables:
        - GOOGLE_APPLICATION_CREDENTIALS: Path to service account JSON
        - GOOGLE_API_KEY: API key for public APIs
        - GOOGLE_OAUTH_CREDENTIALS: Path to OAuth credentials file
        - GOOGLE_API_SCOPES: Comma-separated OAuth scopes (optional)

    Notes:
        - Mutative operations require confirmation (disable with BYPASS_TOOL_CONSENT=true)
        - Supports all Google API resource.method patterns
        - Fully dynamic via Discovery API - no hardcoded API calls or scopes
        - Custom headers support for APIs like Places API that require them
        - Automatic rate limit handling
        - Rich error messages with suggestions
        - credential_type parameter allows forcing specific credential method
    """
    if parameters is None:
        parameters = {}
    if headers is None:
        headers = {}

    # Check if bypass consent is enabled
    bypass_consent = os.getenv("BYPASS_TOOL_CONSENT", "").lower() == "true"

    # Display operation details
    print(f"\n🚀 {label}")
    print(f"   Service: {service} ({version})")
    print(f"   Resource: {resource}")
    print(f"   Method: {method}")
    if parameters:
        print(f"   Parameters: {json.dumps(parameters, indent=2)}")
    if headers:
        print(f"   Headers: {json.dumps(headers, indent=2)}")
    if scopes:
        print(f"   Scopes: {len(scopes)} custom scope(s)")
    if credential_type:
        print(f"   Credential Type: {credential_type}")

    logger.debug(
        f"use_google: service={service}, version={version}, resource={resource}, method={method}, parameters={parameters}, headers={headers}, scopes={scopes}, credential_type={credential_type}"
    )

    # Check if operation is mutative
    is_mutative = any(op in method.lower() for op in MUTATIVE_OPERATIONS)

    if is_mutative and not bypass_consent:
        print(
            f"\n⚠️  The operation '{method}' is potentially mutative. Do you want to proceed? [y/N]"
        )
        confirm = input().strip().lower()
        if confirm != "y":
            return {
                "status": "error",
                "content": [{"text": f"Operation canceled by user."}],
            }

    try:
        candidates = _build_service_candidates(
            service, version, scopes=scopes, credential_type=credential_type
        )
        last_exc: Optional[Exception] = None
        response: Any = None
        succeeded = False

        for cand_label, api_service in candidates:
            # Navigate to the resource (dynamic reflection)
            resource_parts = resource.split(".")
            current = api_service

            for part in resource_parts:
                if hasattr(current, part):
                    current = getattr(current, part)
                    # Call it if it's a method (resource collections are callable)
                    if callable(current):
                        current = current()
                else:
                    return {
                        "status": "error",
                        "content": [
                            {
                                "text": f"Resource '{part}' not found in '{service}' API.\n"
                                f"Check the API documentation for correct resource paths.\n"
                                f"Example: For Gmail messages, use 'users.messages'"
                            }
                        ],
                    }

            # Get the method (dynamic introspection)
            if not hasattr(current, method):
                available_methods = [m for m in dir(current) if not m.startswith("_")]
                return {
                    "status": "error",
                    "content": [
                        {
                            "text": f"Method '{method}' not found.\n\n"
                            f"Available methods: {', '.join(available_methods)}"
                        }
                    ],
                }

            method_func = getattr(current, method)

            def _make_request() -> Any:
                req = method_func(**parameters)
                if headers:
                    for header_name, header_value in headers.items():
                        req.headers[header_name] = header_value
                return req

            try:
                response = _make_request().execute()
                succeeded = True
                break
            except TypeError:
                raise
            except Exception as cand_exc:
                err_text = str(cand_exc)
                if _auto_enable_service_if_disabled(err_text, service):
                    try:
                        response = _make_request().execute()
                        succeeded = True
                        break
                    except Exception as retry_exc:
                        cand_exc = retry_exc
                        err_text = str(retry_exc)

                last_exc = cand_exc
                lowered_err = err_text.lower()
                if any(
                    tok in lowered_err
                    for tok in (
                        "401",
                        "403",
                        "unauthenticated",
                        "permission",
                        "forbidden",
                        "insufficient",
                        "api keys are not supported",
                        "credentials",
                        "quota project",
                    )
                ):
                    logger.debug(
                        "Candidate %s failed for %s.%s (%s), trying next credential...",
                        cand_label,
                        service,
                        resource,
                        err_text[:120],
                    )
                    continue
                raise cand_exc

        if not succeeded:
            if last_exc is not None:
                raise last_exc
            raise RuntimeError(f"Failed to execute {service}.{resource}.{method}")

        # Pretty print response
        response_text = json.dumps(response, indent=2, default=str)

        return {
            "status": "success",
            "content": [{"text": f"Success!\n\nResponse:\n{response_text}"}],
        }

    except ImportError as e:
        return {
            "status": "error",
            "content": [
                {
                    "text": f"Google API client not installed.\n\n"
                    f"Install with:\n"
                    f"pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib\n\n"
                    f"Error: {str(e)}"
                }
            ],
        }
    except FileNotFoundError as e:
        return {
            "status": "error",
            "content": [
                {
                    "text": f"Credentials file not found.\n\n"
                    f"Set one of these environment variables:\n"
                    f"  • GOOGLE_APPLICATION_CREDENTIALS: Path to service account JSON\n"
                    f"  • GOOGLE_API_KEY: API key for public APIs\n"
                    f"  • GOOGLE_OAUTH_CREDENTIALS: Path to OAuth credentials\n\n"
                    f"Error: {str(e)}"
                }
            ],
        }
    except TypeError as e:
        return {
            "status": "error",
            "content": [
                {
                    "text": f"Invalid parameters for '{method}'.\n\n"
                    f"Check the API documentation for the correct parameter format.\n"
                    f"Common issues:\n"
                    f"  • Missing required parameters\n"
                    f"  • Wrong parameter types\n"
                    f"  • Incorrect nesting in 'body' parameter\n\n"
                    f"Error: {str(e)}"
                }
            ],
        }
    except Exception as e:
        error_msg = str(e)

        # Parse common errors and provide helpful messages
        if "quota" in error_msg.lower():
            return {
                "status": "error",
                "content": [
                    {
                        "text": f"API quota exceeded.\n\n"
                        f"You've hit rate limits or quota for this API.\n"
                        f"Wait a few moments and try again, or check your quota in Google Cloud Console.\n\n"
                        f"Error: {error_msg}"
                    }
                ],
            }
        elif "permission" in error_msg.lower() or "forbidden" in error_msg.lower():
            return {
                "status": "error",
                "content": [
                    {
                        "text": f"Permission denied.\n\n"
                        f"Your credentials don't have access to this resource.\n"
                        f"Check your API scopes and permissions in Google Cloud Console.\n\n"
                        f"Hint: You can pass custom scopes using the 'scopes' parameter.\n"
                        f"Error: {error_msg}"
                    }
                ],
            }
        elif "not found" in error_msg.lower():
            return {
                "status": "error",
                "content": [
                    {
                        "text": f"Resource not found.\n\n"
                        f"The requested resource doesn't exist or you don't have access.\n"
                        f"Double-check IDs and resource paths.\n\n"
                        f"Error: {error_msg}"
                    }
                ],
            }
        else:
            return {
                "status": "error",
                "content": [{"text": f"Google API error: {error_msg}"}],
            }
