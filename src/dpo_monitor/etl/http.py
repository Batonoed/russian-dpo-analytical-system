"""HTTP-клиент загрузчиков. Таймауты, ограничение частоты, повторы с нарастающей паузой."""
from __future__ import annotations

import html
import re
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
# Начало файла по расширению. Книга xlsx – тоже zip, xls – составной документ OLE
SIGNATURES = {
    ".zip": (b"PK\x03\x04", b"PK\x05\x06"),
    ".xlsx": (b"PK\x03\x04",),
    ".rar": (b"Rar!\x1a\x07",),
    ".xls": (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",),
    ".7z": (b"7z\xbc\xaf\x27\x1c",),
}


class TransferMeter:
    """Учёт скачанного. Методы вызываются из потоков загрузчика."""

    def started(self) -> None: ...

    def finished(self) -> None: ...

    def received(self, size: int) -> None: ...

    def expected(self, size: int) -> None: ...


class SourceUnavailable(Exception):
    """Источник недоступен после всех повторных попыток. status – код HTTP, если сайт ответил ошибкой,
    kind – вид сбоя для meta.load_runs.error_kind (по умолчанию определяется по коду)."""

    def __init__(self, message: str, status: int | None = None, kind: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind or ("missing" if status in (404, 410) else "unavailable")


def problem_kind(response: httpx.Response) -> str:
    """Вид сбоя для ответа, отклонённого not_a_file: переадресация на сайт ограничения доступа – данные
    недоступны, страница вместо файла – технические работы или вход, другие данные – изменился формат."""
    if response.history and response.url.host.startswith("noaccess."):
        # Минобрнауки уводит запросы не из России на noaccess.minobrnauki.gov.ru со страницей «технические работы».
        # Из России тот же адрес отдаёт файл (проверено 11.12.2026), повтор через несколько часов не поможет
        return "blocked"
    return "maintenance" if re.match(r"\s*<", response.content[:200].decode("utf-8", errors="replace").lstrip("﻿")) \
        else "format"


def not_a_file(response: httpx.Response, file_name: str) -> str | None:
    """Причина, по которой ответ не файл с расширением из file_name, или None. Сайт при технических работах
    или входе по учётной записи отвечает кодом 200 или переадресацией на страницу HTML, поэтому формат
    проверяется по первым байтам, а Content-Type и адрес после переадресаций идут в пояснение."""
    signatures = SIGNATURES.get(Path(file_name).suffix.lower())
    content = response.content
    if signatures is None or content.startswith(signatures):
        return None
    details = []
    if response.history:
        details.append(f"переадресация на {response.url}")
    content_type = response.headers.get("Content-Type", "").split(";")[0].strip()
    if content_type:
        details.append(f"Content-Type {content_type}")
    head = content[:20000].decode("utf-8", errors="replace")
    if re.match(r"\s*<", head.lstrip("﻿")):
        # Заголовок h1–h3 заглушки говорит больше, чем общий title сайта
        heading = re.search(r"<h[1-3][^>]*>(.*?)</h[1-3]>", head, re.IGNORECASE | re.DOTALL) \
            or re.search(r"<title[^>]*>(.*?)</title>", head, re.IGNORECASE | re.DOTALL)
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", heading.group(1))).split()) if heading else ""
        if text:
            details.append(f"«{text[:150]}»")
        what = "страницу HTML"
    elif not content:
        what = "пустой ответ"
    else:
        what = f"данные другого формата (первые байты {content[:8].hex(' ')})"
    return f"вместо файла «{file_name}» сайт вернул {what}" + (f" ({', '.join(details)})" if details else "")


class HttpClient:
    def __init__(self, log: Callable[[str, str], None], *, timeout: float = 60.0, retries: int = 5,
                 min_interval: float = 0.3, backoff_start: float = 2.0, backoff_max: float = 120.0,
                 transport: httpx.BaseTransport | None = None, before_request: Callable[[], None] | None = None,
                 ca_bundle: str | Path | None = None, meter: TransferMeter | None = None) -> None:
        self._log = log
        self._meter = meter or TransferMeter()
        self._before_request = before_request
        self.retries = retries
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

    def request(self, method: str, url: str, *, expect_size: bool = False, **kwargs) -> httpx.Response:
        """expect_size – размер ответа из Content-Length входит в полный объём загрузки (скачивание файла)."""
        delay = self._backoff_start
        last_error = ""
        for attempt in range(1, self.retries + 1):
            if self._before_request:
                self._before_request()
            self._throttle()
            self.requests += 1
            try:
                response = self._send(method, url, expect_size, kwargs)
                if response.status_code not in RETRY_STATUSES:
                    response.raise_for_status()
                    return response
                last_error = f"HTTP {response.status_code}"
                pause = self._retry_after(response) or delay
            except httpx.HTTPStatusError as exc:
                # 4xx кроме 429 – повтор не поможет
                raise SourceUnavailable(f"{url} – HTTP {exc.response.status_code}",
                                        status=exc.response.status_code) from exc
            except httpx.TransportError as exc:
                last_error = f"{type(exc).__name__} – {exc}"
                if "CERTIFICATE_VERIFY_FAILED" in last_error:
                    raise SourceUnavailable(f"{url} – сертификат сайта не прошёл проверку, корневой сертификат "
                                            f"удостоверяющего центра не установлен в системе ({exc})",
                                            kind="certificate") from exc
                pause = delay
            if attempt == self.retries:
                break
            pause = min(pause, self._backoff_max)
            self._log("WARNING", f"Попытка {attempt}/{self.retries} не удалась ({last_error}), повтор через {pause:.0f} с")
            time.sleep(pause)
            delay = min(delay * 2, self._backoff_max)
        raise SourceUnavailable(f"Источник недоступен после {self.retries} попыток. {last_error}")

    def _send(self, method: str, url: str, expect_size: bool, kwargs: dict) -> httpx.Response:
        """Ответ читается частями, чтобы скорость и объём были видны во время скачивания."""
        counted = expected = 0
        self._meter.started()  # ожидание ответа тоже время скачивания
        try:
            response = self._client.send(self._client.build_request(method, url, **kwargs), stream=True)
        except BaseException:
            self._meter.finished()
            raise
        try:
            if response.status_code in RETRY_STATUSES or response.is_error:
                response.read()
                return response
            size = response.headers.get("Content-Length", "")
            if expect_size and size.isdigit():
                expected = int(size)
                self._meter.expected(expected)
            chunks = []
            for chunk in response.iter_bytes():
                chunks.append(chunk)
                self._meter.received(response.num_bytes_downloaded - counted)
                counted = response.num_bytes_downloaded
            response._content = b"".join(chunks)  # то же делает httpx.Response.read()
            if not counted and response._content:  # ответ, прочитанный заранее (тестовый транспорт)
                counted = len(response._content)
                self._meter.received(counted)
            if not expected:  # ответ без заранее известного размера входит в объём после скачивания
                self._meter.expected(counted)
            return response
        except BaseException:
            # Оборванный ответ будет скачан повторно, в объёме его не учитываем
            self._meter.received(-counted)
            self._meter.expected(-expected)
            raise
        finally:
            response.close()
            self._meter.finished()

    def get(self, url: str, **kwargs) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> httpx.Response:
        return self.request("POST", url, **kwargs)
