"""HTTP-клиент загрузчиков. Таймауты, ограничение частоты, повторы с нарастающей паузой."""
from __future__ import annotations

import ssl
import threading
import time
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
import truststore

from dpo_monitor import __version__

RETRY_STATUSES = {429, 500, 502, 503, 504}


class SourceUnavailable(Exception):
    """Источник недоступен после всех повторных попыток."""


class HttpClient:
    def __init__(self, log: Callable[[str, str], None], *, timeout: float = 60.0, retries: int = 5,
                 min_interval: float = 0.3, backoff_start: float = 2.0, backoff_max: float = 120.0,
                 transport: httpx.BaseTransport | None = None, before_request: Callable[[], None] | None = None,
                 ca_bundle: str | Path | None = None) -> None:
        self._log = log
        self._before_request = before_request
        self._retries = retries
        self._min_interval = min_interval
        self._backoff_start = backoff_start
        self._backoff_max = backoff_max
        self._lock = threading.Lock()
        self._last_request = 0.0
        self.requests = 0
        # Системное хранилище сертификатов, так как у госсайтов бывают корни, которых нет в certifi.
        # ca_bundle – собственный набор источника (Росстат подписан сертификатом Минцифры)
        verify = ssl.create_default_context(cafile=str(ca_bundle)) if ca_bundle else truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._client = httpx.Client(timeout=httpx.Timeout(timeout, connect=20.0), follow_redirects=True,
                                    transport=transport, verify=verify,
                                    headers={"User-Agent": f"DPOAnalytics/{__version__}"})

    def close(self) -> None:
        self._client.close()

    def _throttle(self) -> None:
        with self._lock:
            wait = self._last_request + self._min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        value = response.headers.get("Retry-After")
        if not value:
            return None
        if value.isdigit():
            return float(value)
        try:
            return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError):
            return None

    def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        delay = self._backoff_start
        last_error = ""
        for attempt in range(1, self._retries + 1):
            if self._before_request:
                self._before_request()
            self._throttle()
            self.requests += 1
            try:
                response = self._client.request(method, url, **kwargs)
                if response.status_code not in RETRY_STATUSES:
                    response.raise_for_status()
                    return response
                last_error = f"HTTP {response.status_code}"
                pause = self._retry_after(response) or delay
            except httpx.HTTPStatusError as exc:
                # 4xx кроме 429 – повтор не поможет
                raise SourceUnavailable(f"{url} – HTTP {exc.response.status_code}") from exc
            except httpx.TransportError as exc:
                last_error = f"{type(exc).__name__} – {exc}"
                if "CERTIFICATE_VERIFY_FAILED" in last_error:
                    raise SourceUnavailable(f"{url} – сертификат сайта не прошёл проверку, корневой сертификат "
                                            f"удостоверяющего центра не установлен в системе ({exc})") from exc
                pause = delay
            if attempt == self._retries:
                break
            pause = min(pause, self._backoff_max)
            self._log("WARNING", f"Попытка {attempt}/{self._retries} не удалась ({last_error}), повтор через {pause:.0f} с")
            time.sleep(pause)
            delay = min(delay * 2, self._backoff_max)
        raise SourceUnavailable(f"Источник недоступен после {self._retries} попыток. {last_error}")

    def get(self, url: str, **kwargs) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> httpx.Response:
        return self.request("POST", url, **kwargs)
