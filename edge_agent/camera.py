import asyncio
from dataclasses import dataclass

import httpx


class CameraError(Exception):
    pass


@dataclass(frozen=True)
class CameraSpec:
    url: str
    auth: str = "none"
    username: str | None = None
    password: str | None = None
    run_ocr: bool = True
    enabled: bool = True


class SnapshotCamera:
    """Fetches JPEG snapshots from IP cameras over the LAN.

    One pooled client per camera keeps connections alive (and httpx reuses the
    digest challenge), so a capture is a single round-trip. The set of cameras
    can be replaced at runtime when the admin changes settings.
    """

    def __init__(self, specs: dict[int, CameraSpec], timeout_s: float) -> None:
        self._timeout_s = timeout_s
        self._specs: dict[int, CameraSpec] = {}
        self._clients: dict[int, httpx.AsyncClient] = {}
        self._pending_close: list[httpx.AsyncClient] = []
        self.configure(specs)

    def _make_client(self, spec: CameraSpec) -> httpx.AsyncClient:
        auth: httpx.Auth | None = None
        if spec.auth == "basic" and spec.username:
            auth = httpx.BasicAuth(spec.username, spec.password or "")
        elif spec.auth == "digest" and spec.username:
            auth = httpx.DigestAuth(spec.username, spec.password or "")
        return httpx.AsyncClient(
            auth=auth,
            timeout=httpx.Timeout(self._timeout_s, connect=min(0.8, self._timeout_s)),
            limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=30),
            headers={"Cache-Control": "no-cache"},
            verify=False,
        )

    def configure(self, specs: dict[int, CameraSpec]) -> None:
        for gate, client in list(self._clients.items()):
            if specs.get(gate) != self._specs.get(gate):
                self._pending_close.append(client)
                del self._clients[gate]
        self._specs = dict(specs)
        for gate, spec in self._specs.items():
            if gate not in self._clients:
                self._clients[gate] = self._make_client(spec)

    @property
    def gates(self) -> list[int]:
        return sorted(self._specs)

    def spec(self, gate_id: int) -> CameraSpec | None:
        return self._specs.get(gate_id)

    async def snapshot(self, gate_id: int, timeout_s: float | None = None) -> bytes:
        await self._close_pending()
        spec = self._specs.get(gate_id)
        client = self._clients.get(gate_id)
        if spec is None or client is None:
            raise CameraError(f"no camera configured for gate {gate_id}")
        budget = min(timeout_s or self._timeout_s, self._timeout_s)
        try:
            response = await asyncio.wait_for(client.get(spec.url), budget)
            response.raise_for_status()
        except asyncio.TimeoutError as exc:
            raise CameraError(f"snapshot timed out after {budget:.2f}s") from exc
        except httpx.HTTPStatusError as exc:
            raise CameraError(f"camera returned HTTP {exc.response.status_code}") from exc
        except httpx.HTTPError as exc:
            raise CameraError(f"camera unreachable: {exc.__class__.__name__}") from exc

        if not response.headers.get("content-type", "").startswith("image/"):
            raise CameraError("camera did not return an image")
        return response.content

    async def _close_pending(self) -> None:
        while self._pending_close:
            client = self._pending_close.pop()
            try:
                await client.aclose()
            except Exception:
                pass

    async def aclose(self) -> None:
        await self._close_pending()
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()
