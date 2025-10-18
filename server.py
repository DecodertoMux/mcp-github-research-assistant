"""
GitHub Repository Research Assistant MCP Server
Provides tools for searching, analyzing, and comparing GitHub repositories.
"""

import sys
import requests
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any
from cachetools import TTLCache
from mcp.server import Server
from mcp.types import Tool, TextContent

# GitHub API configuration
GITHUB_API_BASE = "https://api.github.com"

# Add a GitHub token here for higher rate limits
GITHUB_TOKEN = None


# Debug output (writes to stderr so it doesn't interfere with MCP protocol on stdout)
def debug_log(message: str):
    """Print debug messages to stderr."""
    print(f"[GitHub MCP] {message}", file=sys.stderr, flush=True)


# Initialize MCP server
app = Server("github-research")
debug_log("MCP Server initialized")

# Cache configuration (TTL in seconds)
search_cache = TTLCache(maxsize=100, ttl=300)  # 5 minutes for search results
repo_cache = TTLCache(maxsize=200, ttl=3600)  # 1 hour for repo details
trending_cache = TTLCache(maxsize=50, ttl=600)  # 10 minutes for trending
debug_log("Cache configured")


class GitHubAPIClient:
    """GitHub API client with rate limiting and caching support."""

    def __init__(self, token: Optional[str] = None):
        self.token = token
        self.session = requests.Session()
        if token:
            self.session.headers.update({"Authorization": f"token {token}"})
            debug_log("GitHub token configured")
        else:
            debug_log("No GitHub token: using unauthenticated access (60 req/hour)")
        self.session.headers.update(
            {
                "Accept": "application/vnd.github.v3+json",
                "User-Agent": "MCP-GitHub-Research-Assistant",
            }
        )

    def _make_request(
        self, endpoint: str, params: Optional[Dict] = None
    ) -> Dict[str, Any]:
        """Make a GitHub API request with error handling."""
        url = f"{GITHUB_API_BASE}{endpoint}"

        try:
            debug_log(f"Making request to: {endpoint}")
            response = self.session.get(url, params=params, timeout=10)

            # Check rate limit
            remaining = response.headers.get("X-RateLimit-Remaining")
            limit = response.headers.get("X-RateLimit-Limit")
            reset_time = response.headers.get("X-RateLimit-Reset")

            if remaining and limit:
                debug_log(f"Rate limit: {remaining}/{limit} remaining")

            # Only warn if we have less than 5 requests remaining (not 10)
            if remaining and int(remaining) < 5:
                reset_dt = datetime.fromtimestamp(int(reset_time), tz=timezone.utc)
                debug_log(
                    f"WARNING: Only {remaining} requests remaining. Resets at {reset_dt}"
                )
                return {
                    "error": f"Rate limit nearly exceeded ({remaining} remaining). Resets at {reset_dt.strftime('%H:%M:%S')}"
                }

            if response.status_code == 403:
                debug_log(f"ERROR: Rate limit exceeded (403)")
                return {
                    "error": "Rate limit exceeded. Please add a GitHub token or wait for reset."
                }
            elif response.status_code == 404:
                debug_log(f"ERROR: Repository not found (404)")
                return {"error": "Repository not found."}
            elif response.status_code != 200:
                debug_log(f"ERROR: GitHub API error {response.status_code}")
                return {"error": f"GitHub API error: {response.status_code}"}

            debug_log(f"Request successful")
            return response.json()

        except requests.exceptions.Timeout:
            return {"error": "Request timed out. Please try again."}
        except requests.exceptions.RequestException as e:
            return {"error": f"Network error: {str(e)}"}

    def search_repositories(
        self,
        query: str,
        language: Optional[str] = None,
        stars_min: Optional[int] = None,
        sort: str = "stars",
        per_page: int = 10,
    ) -> Dict[str, Any]:
        """Search GitHub repositories."""
        # Build search query
        q_parts = [query]
        if language:
            q_parts.append(f"language:{language}")
        if stars_min:
            q_parts.append(f"stars:>={stars_min}")

        search_query = " ".join(q_parts)

        # Check cache
        cache_key = f"search:{search_query}:{sort}:{per_page}"
        if cache_key in search_cache:
            debug_log(f"Cache HIT for search: {search_query}")
            return search_cache[cache_key]

        debug_log(f"Cache MISS for search: {search_query}")
        # Make request
        params = {
            "q": search_query,
            "sort": sort,
            "order": "desc",
            "per_page": per_page,
        }

        result = self._make_request("/search/repositories", params)

        if "error" not in result:
            search_cache[cache_key] = result

        return result

    def get_repository(self, owner: str, repo: str) -> Dict[str, Any]:
        """Get detailed repository information."""
        cache_key = f"repo:{owner}/{repo}"
        if cache_key in repo_cache:
            debug_log(f"Cache HIT for repo: {owner}/{repo}")
            return repo_cache[cache_key]

        debug_log(f"Cache MISS for repo: {owner}/{repo}")
        result = self._make_request(f"/repos/{owner}/{repo}")

        if "error" not in result:
            repo_cache[cache_key] = result

        return result

    def get_repo_readme(self, owner: str, repo: str) -> Optional[str]:
        """Get repository README (first 500 chars)."""
        readme = self._make_request(f"/repos/{owner}/{repo}/readme")

        if "error" in readme or "content" not in readme:
            return None

        # Decode base64 content
        import base64

        try:
            content = base64.b64decode(readme["content"]).decode("utf-8")
            return content[:500] + ("..." if len(content) > 500 else "")
        except Exception:
            return None

    def get_repo_activity(self, owner: str, repo: str) -> Dict[str, Any]:
        """Get repository activity information."""
        # Get commits
        commits = self._make_request(f"/repos/{owner}/{repo}/commits", {"per_page": 1})

        return {
            "last_commit": (
                commits[0] if isinstance(commits, list) and commits else None
            ),
            "has_commits": isinstance(commits, list) and len(commits) > 0,
        }


# Initialize GitHub client
github_client = GitHubAPIClient(GITHUB_TOKEN)


def format_repo_summary(repo: Dict[str, Any], index: Optional[int] = None) -> str:
    """Format a repository as a summary line."""
    stars = repo.get("stargazers_count", 0)
    forks = repo.get("forks_count", 0)
    language = repo.get("language", "N/A")
    description = repo.get("description", "No description")
    full_name = repo.get("full_name", "")

    # Format updated date
    updated = repo.get("updated_at", "")
    if updated:
        try:
            updated_dt = datetime.strptime(updated, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc
            )
            updated = updated_dt.strftime("%b %Y")
        except Exception:
            pass

    prefix = f"{index}. " if index else "- "

    return f"{prefix}**{full_name}** Stars: {stars:,} | Forks: {forks:,} | Language: {language}\n   {description}\n   Updated: {updated}"


def format_date_relative(date_str: str) -> str:
    """Format a date string as relative time."""
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
        now = datetime.now(timezone.utc)
        delta = now - dt

        if delta.days > 365:
            return f"{delta.days // 365} year{'s' if delta.days // 365 > 1 else ''} ago"
        elif delta.days > 30:
            return f"{delta.days // 30} month{'s' if delta.days // 30 > 1 else ''} ago"
        elif delta.days > 0:
            return f"{delta.days} day{'s' if delta.days > 1 else ''} ago"
        elif delta.seconds > 3600:
            return f"{delta.seconds // 3600} hour{'s' if delta.seconds // 3600 > 1 else ''} ago"
        else:
            return "recently"
    except Exception:
        return date_str


@app.list_tools()
async def list_tools() -> list[Tool]:
    """List available GitHub research tools."""
    return [
        Tool(
            name="search_repos",
            description="Search GitHub repositories by keyword, language, or topic. Returns top results with key metrics.",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query (e.g., 'web framework', 'cli tool', 'machine learning')",
                    },
                    "language": {
                        "type": "string",
                        "description": "Filter by programming language (e.g., 'Python', 'JavaScript', 'Rust')",
                    },
                    "stars_min": {
                        "type": "integer",
                        "description": "Minimum number of stars (e.g., 1000)",
                    },
                    "sort": {
                        "type": "string",
                        "enum": ["stars", "forks", "updated"],
                        "description": "Sort results by (default: stars)",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Number of results to return (default: 10, max: 30)",
                    },
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="get_repo_details",
            description="Get detailed information about a specific GitHub repository including stats, topics, and README preview.",
            inputSchema={
                "type": "object",
                "properties": {
                    "owner": {
                        "type": "string",
                        "description": "Repository owner/organization (e.g., 'facebook')",
                    },
                    "repo": {
                        "type": "string",
                        "description": "Repository name (e.g., 'react')",
                    },
                },
                "required": ["owner", "repo"],
            },
        ),
        Tool(
            name="compare_repos",
            description="Compare 2-3 GitHub repositories side by side with stats and metrics.",
            inputSchema={
                "type": "object",
                "properties": {
                    "repos": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of repositories in 'owner/repo' format (e.g., ['facebook/react', 'vuejs/vue'])",
                        "minItems": 2,
                        "maxItems": 3,
                    }
                },
                "required": ["repos"],
            },
        ),
        Tool(
            name="get_trending",
            description="Get trending GitHub repositories by language and time period.",
            inputSchema={
                "type": "object",
                "properties": {
                    "language": {
                        "type": "string",
                        "description": "Programming language (e.g., 'Python', 'JavaScript', 'Go')",
                    },
                    "since": {
                        "type": "string",
                        "enum": ["daily", "weekly", "monthly"],
                        "description": "Time period (default: weekly)",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Number of results (default: 10)",
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="check_repo_activity",
            description="Check if a GitHub repository is actively maintained. Shows last commit date, recent activity, and contributor count.",
            inputSchema={
                "type": "object",
                "properties": {
                    "owner": {
                        "type": "string",
                        "description": "Repository owner/organization",
                    },
                    "repo": {"type": "string", "description": "Repository name"},
                },
                "required": ["owner", "repo"],
            },
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    """Handle tool calls."""

    if name == "search_repos":
        return await handle_search_repos(arguments)
    elif name == "get_repo_details":
        return await handle_get_repo_details(arguments)
    elif name == "compare_repos":
        return await handle_compare_repos(arguments)
    elif name == "get_trending":
        return await handle_get_trending(arguments)
    elif name == "check_repo_activity":
        return await handle_check_repo_activity(arguments)
    else:
        return [TextContent(type="text", text=f"Unknown tool: {name}")]


async def handle_search_repos(args: dict) -> list[TextContent]:
    """Handle search_repos tool."""
    query = args["query"]
    language = args.get("language")
    stars_min = args.get("stars_min")
    sort = args.get("sort", "stars")
    limit = min(args.get("limit", 10), 30)

    result = github_client.search_repositories(
        query=query, language=language, stars_min=stars_min, sort=sort, per_page=limit
    )

    if "error" in result:
        return [TextContent(type="text", text=result["error"])]

    total = result.get("total_count", 0)
    items = result.get("items", [])

    if not items:
        return [TextContent(type="text", text=f"No repositories found for '{query}'.")]

    # Format response
    output = [f"# Search Results: {query}"]

    if language:
        output.append(f"**Language:** {language}")
    if stars_min:
        output.append(f"**Min Stars:** {stars_min:,}")

    output.append(f"**Total found:** {total:,} (showing top {len(items)})\n")

    for idx, repo in enumerate(items, 1):
        output.append(format_repo_summary(repo, idx))

    return [TextContent(type="text", text="\n".join(output))]


async def handle_get_repo_details(args: dict) -> list[TextContent]:
    """Handle get_repo_details tool."""
    owner = args["owner"]
    repo_name = args["repo"]

    repo = github_client.get_repository(owner, repo_name)

    if "error" in repo:
        return [TextContent(type="text", text=repo["error"])]

    # Get README preview
    readme_preview = github_client.get_repo_readme(owner, repo_name)

    # Format response
    output = [f"# {repo['full_name']}"]

    if repo.get("description"):
        output.append(f"*{repo['description']}*\n")

    # Overview section
    output.append("## Overview")
    output.append(f"**Stars:** {repo.get('stargazers_count', 0):,}")
    output.append(f"**Forks:** {repo.get('forks_count', 0):,}")
    output.append(f"**Watchers:** {repo.get('watchers_count', 0):,}")
    output.append(f"**Open Issues:** {repo.get('open_issues_count', 0):,}")
    output.append(f"**Language:** {repo.get('language', 'N/A')}")

    if repo.get("license"):
        output.append(f"**License:** {repo['license'].get('name', 'Unknown')}")

    # Activity section
    output.append("\n## Activity")
    created = format_date_relative(repo.get("created_at", ""))
    updated = format_date_relative(repo.get("updated_at", ""))
    pushed = format_date_relative(repo.get("pushed_at", ""))

    output.append(f"**Created:** {created}")
    output.append(f"**Updated:** {updated}")
    output.append(f"**Last Push:** {pushed}")

    # Topics
    if repo.get("topics"):
        output.append(f"\n## Topics")
        output.append(", ".join([f"`{t}`" for t in repo["topics"]]))

    # Homepage
    if repo.get("homepage"):
        output.append(f"\n**Homepage:** {repo['homepage']}")

    # README preview
    if readme_preview:
        output.append("\n## README Preview")
        output.append(f"```\n{readme_preview}\n```")

    return [TextContent(type="text", text="\n".join(output))]


async def handle_compare_repos(args: dict) -> list[TextContent]:
    """Handle compare_repos tool."""
    repo_ids = args["repos"]

    if len(repo_ids) < 2 or len(repo_ids) > 3:
        return [
            TextContent(type="text", text="Please provide 2-3 repositories to compare.")
        ]

    # Fetch all repos
    repos_data = []
    for repo_id in repo_ids:
        parts = repo_id.split("/")
        if len(parts) != 2:
            return [
                TextContent(
                    type="text", text=f"Invalid format: {repo_id}. Use 'owner/repo'."
                )
            ]

        owner, repo_name = parts
        repo = github_client.get_repository(owner, repo_name)

        if "error" in repo:
            return [
                TextContent(
                    type="text", text=f"Error fetching {repo_id}: {repo['error']}"
                )
            ]

        repos_data.append(repo)

    # Format comparison table
    output = ["# Repository Comparison\n"]

    # Repository names
    names = " | ".join([f"**{r['name']}**" for r in repos_data])
    divider = " | ".join(["---" for _ in repos_data])
    output.append(f"| Metric | {names} |")
    output.append(f"| --- | {divider} |")

    # Stars
    stars = " | ".join([f"{r.get('stargazers_count', 0):,}" for r in repos_data])
    output.append(f"| Stars | {stars} |")

    # Forks
    forks = " | ".join([f"{r.get('forks_count', 0):,}" for r in repos_data])
    output.append(f"| Forks | {forks} |")

    # Open Issues
    issues = " | ".join([f"{r.get('open_issues_count', 0):,}" for r in repos_data])
    output.append(f"| Open Issues | {issues} |")

    # Language
    languages = " | ".join([r.get("language", "N/A") for r in repos_data])
    output.append(f"| Language | {languages} |")

    # License
    licenses = " | ".join(
        [
            r.get("license", {}).get("spdx_id", "None") if r.get("license") else "None"
            for r in repos_data
        ]
    )
    output.append(f"| License | {licenses} |")

    # Last updated
    updated = " | ".join(
        [format_date_relative(r.get("updated_at", "")) for r in repos_data]
    )
    output.append(f"| Updated | {updated} |")

    # Created
    created = " | ".join(
        [format_date_relative(r.get("created_at", "")) for r in repos_data]
    )
    output.append(f"| Created | {created} |")

    # Size
    sizes = " | ".join([f"{r.get('size', 0):,} KB" for r in repos_data])
    output.append(f"| Size | {sizes} |")

    # Add descriptions
    output.append("\n## Descriptions\n")
    for repo in repos_data:
        desc = repo.get("description", "No description")
        output.append(f"**{repo['full_name']}:** {desc}\n")

    return [TextContent(type="text", text="\n".join(output))]


async def handle_get_trending(args: dict) -> list[TextContent]:
    """Handle get_trending tool."""
    language = args.get("language", "")
    since = args.get("since", "weekly")
    limit = args.get("limit", 10)

    # Map time period to date range
    date_map = {"daily": 1, "weekly": 7, "monthly": 30}
    days = date_map.get(since, 7)
    date_threshold = (datetime.now(timezone.utc) - timedelta(days=days)).strftime(
        "%Y-%m-%d"
    )

    # Build query for recently created/updated repos with high stars
    cache_key = f"trending:{language}:{since}"

    if cache_key in trending_cache:
        result = trending_cache[cache_key]
    else:
        query = f"created:>{date_threshold}"
        if language:
            query += f" language:{language}"

        result = github_client.search_repositories(
            query=query, sort="stars", per_page=limit
        )

        if "error" not in result:
            trending_cache[cache_key] = result

    if "error" in result:
        return [TextContent(type="text", text=result["error"])]

    items = result.get("items", [])

    if not items:
        lang_text = f" for {language}" if language else ""
        return [
            TextContent(type="text", text=f"No trending repositories found{lang_text}.")
        ]

    # Format response
    output = [f"# Trending Repositories ({since.capitalize()})"]

    if language:
        output.append(f"**Language:** {language}")

    output.append(f"**Showing:** {len(items)} repositories\n")

    for idx, repo in enumerate(items, 1):
        output.append(format_repo_summary(repo, idx))

    return [TextContent(type="text", text="\n".join(output))]


async def handle_check_repo_activity(args: dict) -> list[TextContent]:
    """Handle check_repo_activity tool."""
    owner = args["owner"]
    repo_name = args["repo"]

    # Get repo details
    repo = github_client.get_repository(owner, repo_name)

    if "error" in repo:
        return [TextContent(type="text", text=repo["error"])]

    # Get activity info
    activity = github_client.get_repo_activity(owner, repo_name)

    # Format response
    output = [f"# Activity Check: {repo['full_name']}\n"]

    # Last push date
    pushed_at = repo.get("pushed_at")
    if pushed_at:
        pushed_dt = datetime.strptime(pushed_at, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
        days_since = (datetime.now(timezone.utc) - pushed_dt).days

        output.append(
            f"**Last Push:** {format_date_relative(pushed_at)} ({pushed_at.split('T')[0]})"
        )

        # Determine if repo is active
        if days_since < 30:
            status = "**Active**: Recently updated"
        elif days_since < 90:
            status = "**Moderate**: Updated within 3 months"
        elif days_since < 180:
            status = "**Slow**: No updates in 3+ months"
        else:
            status = "**Inactive**: No updates in 6+ months"

        output.append(f"**Status:** {status}")

    # Last commit info
    if activity.get("has_commits"):
        last_commit = activity["last_commit"]
        if last_commit:
            commit_msg = (
                last_commit.get("commit", {}).get("message", "").split("\n")[0][:60]
            )
            commit_date = (
                last_commit.get("commit", {}).get("author", {}).get("date", "")
            )
            if commit_date:
                output.append(f"\n**Last Commit:** {format_date_relative(commit_date)}")
                output.append(f"*Message:* {commit_msg}")

    # Stats
    output.append("\n## Statistics")
    output.append(f"**Open Issues:** {repo.get('open_issues_count', 0):,}")
    output.append(f"**Forks:** {repo.get('forks_count', 0):,}")
    output.append(f"**Stars:** {repo.get('stargazers_count', 0):,}")

    # Additional indicators
    output.append("\n## Indicators")

    has_issues = repo.get("has_issues", False)
    output.append(f"{'Yes' if has_issues else 'No'}: Issue tracking enabled")

    has_wiki = repo.get("has_wiki", False)
    output.append(f"{'Yes' if has_wiki else 'No'}: Wiki enabled")

    archived = repo.get("archived", False)
    if archived:
        output.append("**ARCHIVED**: No longer maintained")

    disabled = repo.get("disabled", False)
    if disabled:
        output.append("**DISABLED**: Repository is disabled")

    return [TextContent(type="text", text="\n".join(output))]


async def main():
    """Run the MCP server."""
    from mcp.server.stdio import stdio_server

    debug_log("=" * 50)
    debug_log("GitHub Repository Research Assistant: MCP Server")
    debug_log("=" * 50)
    debug_log(f"GitHub API Base: {GITHUB_API_BASE}")
    debug_log(
        f"Token Status: {'Configured' if GITHUB_TOKEN else 'Not configured (60 req/hr limit)'}"
    )
    debug_log("Server starting...")
    debug_log("=" * 50)

    async with stdio_server() as (read_stream, write_stream):
        debug_log("Server is running and waiting for requests...")
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    import asyncio

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        debug_log("Server stopped by user")
    except Exception as e:
        debug_log(f"Server error: {e}")
        raise
