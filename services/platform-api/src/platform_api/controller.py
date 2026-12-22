"""chaos-controller's HTTP API, as the platform API calls it (ADR 0054).

Three calls: the scenarios, starting a fault, stopping one. Every one carries the user's
FAULT_TOKEN, which the controller checks; the token stays here, never in an answer to a
browser. Listing faults needs no call: they are in platform-db (`chaos.faults`).

Every failure is a ControllerError with the status the API answers and why:

| What happened                          | The API answers |
| -------------------------------------- | --------------- |
| no FAULT_TOKEN set                     | 503             |
| the controller cannot be reached       | 503             |
| the controller refuses the token (401) | 503             |
| unknown scenario (400)                 | 422             |
| no such fault (404)                    | 404             |
| a fault is already running (409)       | 409             |
| a target failed (502)                  | 502             |
| anything else                          | 502             |
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

import httpx
from pydantic import SecretStr


class ControllerError(RuntimeError):
    """A call that did not do what was asked: `status` and `message` for the API's
    answer, and `reason` for its log (it may name hosts a browser has no use for)."""

    def __init__(self, status: int, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.reason = reason or message


# The controller's answer -> the API's: its own mistakes are the platform's, not the user's.
_PASSED_ON: dict[int, HTTPStatus] = {
    HTTPStatus.BAD_REQUEST: HTTPStatus.UNPROCESSABLE_ENTITY,
    HTTPStatus.NOT_FOUND: HTTPStatus.NOT_FOUND,
    HTTPStatus.CONFLICT: HTTPStatus.CONFLICT,
    HTTPStatus.BAD_GATEWAY: HTTPStatus.BAD_GATEWAY,
}


class Controller:
    def __init__(
        self,
        url: str,
        token: SecretStr | None,
        *,
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.url = url
        self._token = token
        self._http = httpx.Client(base_url=url, timeout=timeout_s, transport=transport)

    def scenarios(self) -> list[dict[str, Any]]:
        found = self._call("GET", "/scenarios")
        if not isinstance(found, list):
            raise ControllerError(HTTPStatus.BAD_GATEWAY, "/scenarios: not a list")
        return found

    def start(self, scenario: str, duration_s: int | None) -> dict[str, Any]:
        body: dict[str, Any] = {"scenario": scenario}
        if duration_s is not None:
            body["duration_s"] = duration_s
        return self._fault(self._call("POST", "/faults", body))

    def stop(self, fault_id: int) -> dict[str, Any]:
        return self._fault(self._call("POST", f"/faults/{fault_id}/stop"))

    def close(self) -> None:
        self._http.close()

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        if self._token is None:
            raise ControllerError(HTTPStatus.SERVICE_UNAVAILABLE, "chaos is not set up here")
        headers = {"Authorization": f"Bearer {self._token.get_secret_value()}"}
        try:
            response = self._http.request(method, path, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ControllerError(
                HTTPStatus.SERVICE_UNAVAILABLE, "chaos controller not reachable", repr(exc)
            ) from exc
        if response.status_code == HTTPStatus.UNAUTHORIZED:
            raise ControllerError(
                HTTPStatus.SERVICE_UNAVAILABLE, "chaos controller refused the API's token"
            )
        if not response.is_success:
            raise ControllerError(
                _PASSED_ON.get(response.status_code, HTTPStatus.BAD_GATEWAY),
                _message(response),
            )
        try:
            return response.json()
        except ValueError as exc:
            raise ControllerError(HTTPStatus.BAD_GATEWAY, f"{path}: not JSON") from exc

    @staticmethod
    def _fault(found: Any) -> dict[str, Any]:
        if not isinstance(found, dict) or not isinstance(found.get("id"), int):
            raise ControllerError(HTTPStatus.BAD_GATEWAY, "a fault without an id")
        return found


def _message(response: httpx.Response) -> str:
    """The controller's own words ({"error", "message"}), or its status."""
    try:
        found = response.json()
    except ValueError:
        found = None
    if isinstance(found, dict) and isinstance(found.get("message"), str):
        return str(found["message"])[:500]
    return f"chaos controller answered {response.status_code}"
