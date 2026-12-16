"""What the controller acts through over HTTP: Toxiproxy's API (between shop-orders and its
database, ADR 0015) and the shop's fault hooks (ADR 0018).

Every call either does what it says or raises TargetError. Healing is idempotent: healing
something that is not broken is not an error, so it is safe to heal everything at start.
"""

from typing import Any

import httpx

TIMEOUT_S = 5.0
LATENCY_TOXIC = "chaos_latency"  # the one toxic the controller adds; removed by name


class TargetError(RuntimeError):
    """A target refused a request, or could not be reached."""


class Toxiproxy:
    """One proxy in Toxiproxy (orders-db)."""

    def __init__(
        self, url: str, proxy: str, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.proxy = proxy
        self._http = httpx.AsyncClient(base_url=url, timeout=TIMEOUT_S, transport=transport)

    async def disable(self) -> None:
        """Closes every connection through the proxy and refuses new ones: to shop-orders,
        the database is gone."""
        await self._call("POST", f"/proxies/{self.proxy}", json={"enabled": False})

    async def add_latency(self, latency_ms: int, jitter_ms: int) -> None:
        """Delays everything the database sends back by latency_ms ± jitter_ms."""
        await self._remove_latency()  # one at a time: Toxiproxy refuses a second of one name
        toxic = {
            "name": LATENCY_TOXIC,
            "type": "latency",
            "stream": "downstream",
            "toxicity": 1.0,
            "attributes": {"latency": latency_ms, "jitter": jitter_ms},
        }
        await self._call("POST", f"/proxies/{self.proxy}/toxics", json=toxic)

    async def heal(self) -> None:
        await self._call("POST", f"/proxies/{self.proxy}", json={"enabled": True})
        await self._remove_latency()

    async def state(self) -> dict[str, Any]:
        """The proxy as Toxiproxy sees it, with its toxics."""
        response = await self._call("GET", f"/proxies/{self.proxy}")
        state: dict[str, Any] = response.json()
        return state

    async def close(self) -> None:
        await self._http.aclose()

    async def _remove_latency(self) -> None:
        await self._call("DELETE", f"/proxies/{self.proxy}/toxics/{LATENCY_TOXIC}", missing_ok=True)

    async def _call(
        self, method: str, path: str, json: Any = None, missing_ok: bool = False
    ) -> httpx.Response:
        try:
            response = await self._http.request(method, path, json=json)
        except httpx.HTTPError as exc:
            raise TargetError(f"toxiproxy: {exc!r}") from exc
        if response.is_success or (missing_ok and response.status_code == 404):
            return response
        raise TargetError(f"toxiproxy: {method} {path}: {response.status_code} {response.text}")


class Hooks:
    """One shop service's fault hooks: /admin/faults, behind the fault token."""

    def __init__(
        self,
        service: str,
        url: str,
        token: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.service = service
        self._http = httpx.AsyncClient(
            base_url=url,
            timeout=TIMEOUT_S,
            transport=transport,
            headers={"Authorization": f"Bearer {token}"},
        )

    async def set(
        self,
        *,
        duration_s: int,
        error_rate: float = 0.0,
        latency_ms: int = 0,
        leak_mb_per_s: int = 0,
    ) -> None:
        """Replaces the service's faults. They switch off by themselves after duration_s,
        even if the controller is gone by then."""
        body: dict[str, Any] = {"duration_s": duration_s}
        if error_rate:
            body["error_rate"] = error_rate
        if latency_ms:
            body["latency_ms"] = latency_ms
        if leak_mb_per_s:
            body["leak_mb_per_s"] = leak_mb_per_s
        await self._call("PUT", body)

    async def clear(self) -> None:
        """Switches every fault off and frees leaked memory."""
        await self._call("DELETE")

    async def close(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, body: Any = None) -> None:
        try:
            response = await self._http.request(method, "/admin/faults", json=body)
        except httpx.HTTPError as exc:
            raise TargetError(f"{self.service}: {exc!r}") from exc
        if not response.is_success:
            raise TargetError(
                f"{self.service}: {method} /admin/faults: {response.status_code} {response.text}"
            )
