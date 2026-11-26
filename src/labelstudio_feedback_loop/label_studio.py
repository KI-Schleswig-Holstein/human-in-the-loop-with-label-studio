"""Small JSON API client for Label Studio."""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen


class LabelStudioClient:
    """Small JSON API client for the endpoints used by this demo."""

    def __init__(self, base_url: str, api_key: str, auth_scheme: str = "Token") -> None:
        if auth_scheme not in {"Token", "Bearer"}:
            raise ValueError("LABEL_STUDIO_AUTH_SCHEME must be Token or Bearer.")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.auth_scheme = auth_scheme
        self._access_token = ""
        self._access_token_refresh_at = 0.0

    def _get_access_token(self) -> str:
        if self._access_token and time.monotonic() < self._access_token_refresh_at:
            return self._access_token

        path = "/api/token/refresh/"
        request = Request(
            f"{self.base_url}{path}",
            data=json.dumps({"refresh": self.api_key}).encode("utf-8"),
            method="POST",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=30) as response:
                content = response.read()
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Label Studio returned HTTP {error.code} for POST {path}: {detail}"
            ) from error
        except URLError as error:
            raise RuntimeError(
                f"Could not reach Label Studio at {self.base_url}: {error.reason}"
            ) from error

        try:
            payload = json.loads(content)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise RuntimeError(
                "Label Studio returned invalid JSON for the token refresh."
            ) from error
        if not isinstance(payload, dict) or not isinstance(payload.get("access"), str):
            raise RuntimeError("Label Studio did not return an access token.")

        self._access_token = payload["access"]
        self._access_token_refresh_at = time.monotonic() + 240
        return self._access_token

    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> Any:
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        token = self._get_access_token() if self.auth_scheme == "Bearer" else self.api_key
        request = Request(
            f"{self.base_url}{path}",
            data=payload,
            method=method,
            headers={
                "Authorization": f"{self.auth_scheme} {token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=30) as response:
                content = response.read()
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Label Studio returned HTTP {error.code} for {method} {path}: {detail}"
            ) from error
        except URLError as error:
            raise RuntimeError(
                f"Could not reach Label Studio at {self.base_url}: {error.reason}"
            ) from error

        if not content:
            return None
        return json.loads(content)

    def list_items(self, resource: str, query: dict[str, str]) -> list[dict[str, Any]]:
        path = f"/api/{resource}/?{urlencode(query)}"
        items: list[dict[str, Any]] = []

        while path:
            page = self.request("GET", path)
            if isinstance(page, list):
                items.extend(item for item in page if isinstance(item, dict))
                break
            if isinstance(page, dict) and isinstance(page.get("results"), list):
                page_items = page["results"]
            elif (
                isinstance(page, dict)
                and isinstance(page.get("tasks"), list)
                and isinstance(page.get("total"), int)
            ):
                page_items = page["tasks"]
                items.extend(item for item in page_items if isinstance(item, dict))
                if len(items) >= page["total"]:
                    break
                if not page_items:
                    raise RuntimeError(
                        f"Label Studio returned an empty page before all /api/{resource}/ items were read."
                    )

                parsed = urlsplit(path)
                query = dict(parse_qsl(parsed.query, keep_blank_values=True))
                query["page"] = str(int(query.get("page", "1")) + 1)
                path = urlunsplit(("", "", parsed.path, urlencode(query), ""))
                continue
            else:
                raise RuntimeError(f"Unexpected paginated response from /api/{resource}/.")
            items.extend(item for item in page_items if isinstance(item, dict))

            next_page = page.get("next")
            if not next_page:
                break
            parsed = urlsplit(str(next_page))
            if parsed.netloc and parsed.netloc != urlsplit(self.base_url).netloc:
                raise RuntimeError("Label Studio returned a pagination URL on another host.")
            path = parsed.path + (f"?{parsed.query}" if parsed.query else "")

        return items

    def get_or_create_project(self, name: str, label_config: str) -> int:
        projects = self.list_items("projects", {"page_size": "100"})
        for project in projects:
            if project.get("title") == name and project.get("id") is not None:
                project_id = int(project["id"])
                if project.get("label_config") != label_config:
                    self.request(
                        "PATCH",
                        f"/api/projects/{project_id}/",
                        {"label_config": label_config},
                    )
                return project_id

        project = self.request(
            "POST",
            "/api/projects/",
            {"title": name, "label_config": label_config},
        )
        if not isinstance(project, dict) or project.get("id") is None:
            raise RuntimeError("Label Studio did not return an ID for the new project.")
        return int(project["id"])

    def list_tasks(self, project_id: int) -> list[dict[str, Any]]:
        return self.list_items(
            "tasks",
            {"project": str(project_id), "page_size": "100", "fields": "all"},
        )

    def create_task(self, project_id: int, data: dict[str, Any]) -> None:
        self.request("POST", "/api/tasks/", {"project": project_id, "data": data})

    def delete_task(self, task_id: int) -> None:
        self.request("DELETE", f"/api/tasks/{task_id}/")
