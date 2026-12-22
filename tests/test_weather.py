"""Тесты погоды (app/brain/weather.py): только фейковая session, без сети и сна.

Фейки повторяют ровно тот интерфейс, которым пользуется модуль:
``session.get(url, params, timeout) -> response``, у ответа есть только
``status_code`` и ``json()``. Реальные HTTP-вызовы в тестах запрещены
автофикстурой — если модуль случайно пойдёт в сеть, тест упадёт.
"""
from __future__ import annotations

import copy
import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest
import requests

from app.brain import weather
from app.brain.weather import (
    CACHE_TTL,
    DEFAULT_CITY,
    FORECAST_URL,
    GEOCODING_URL,
    SOURCE,
    WMO_DESCRIPTIONS,
    WeatherError,
    best_window,
    clear_cache,
    describe_code,
    fetch_forecast,
    format_weather,
    geocode_city,
    get_weather,
    weather_answer,
    window_answer,
)

BASE_DATE = date(2026, 12, 21)

EXPECTED_CURRENT: dict[str, Any] = {
    "temp": -4.2,
    "feels_like": -8.1,
    "humidity": 78,
    "wind_speed": 4.5,
    "description": "облачно",
    "code": 3,
    "time": "2026-12-21T13:30",
}

EXPECTED_TODAY: dict[str, Any] = {
    "date": "2026-12-21",
    "description": "облачно",
    "code": 3,
    "tmin": -6.0,
    "tmax": -1.0,
    "precipitation_probability": 20,
    "sunrise": "2026-12-21T08:50",
    "sunset": "2026-12-21T16:00",
}

EXPECTED_TOMORROW: dict[str, Any] = {
    "date": "2026-12-22",
    "description": "небольшой снег",
    "code": 71,
    "tmin": -7.5,
    "tmax": -2.2,
    "precipitation_probability": 80,
    "sunrise": "2026-12-22T08:50",
    "sunset": "2026-12-22T16:00",
}

EXPECTED_TEXT_TWO_DAYS = (
    "Москва: сейчас -4°, ощущается как -8°, облачно. "
    "Влажность 78%, ветер 4,5 м/с. "
    "Сегодня, 21.12: от -6° до -1°, облачно, вероятность осадков 20%. "
    "Завтра, 22.12: от -8° до -2°, небольшой снег, вероятность осадков 80%."
)

_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")


def sentence_count(text: str) -> int:
    """Сколько предложений в тексте (точки внутри «21.12» не считаются)."""
    return len(_SENTENCE_END.findall(text))


# --------------------------------------------------------------------------- #
# фейковые session/response и заготовки ответов Open-Meteo
# --------------------------------------------------------------------------- #


class FakeResponse:
    """Минимальный ответ в духе requests.Response: только status_code и json()."""

    def __init__(
        self,
        payload: Any = None,
        status_code: int = 200,
        json_exc: BaseException | None = None,
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self._json_exc = json_exc

    def json(self) -> Any:
        if self._json_exc is not None:
            raise self._json_exc
        return copy.deepcopy(self._payload)


class FakeSession:
    """Фейковая session: пишет вызовы и отдаёт заготовки по URL.

    ``geocode``/``forecast`` — это FakeResponse, исключение (тогда get его
    бросит) или функция ``(params, timeout) -> FakeResponse``.
    """

    def __init__(self, geocode: Any = None, forecast: Any = None) -> None:
        self.geocode = geocode
        self.forecast = forecast
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def get(self, url: str, params: Any = None, timeout: Any = None) -> Any:
        with self._lock:
            self.calls.append(
                {"url": url, "params": copy.deepcopy(params), "timeout": timeout}
            )
        if url == GEOCODING_URL:
            target = self.geocode
        elif url == FORECAST_URL:
            target = self.forecast
        else:
            raise AssertionError(f"неожиданный URL: {url}")
        if isinstance(target, BaseException):
            raise target
        if callable(target) and not isinstance(target, FakeResponse):
            target = target(params, timeout)
        if target is None:
            raise AssertionError(f"нет заготовленного ответа для {url}")
        return target

    @property
    def urls(self) -> list[str]:
        return [call["url"] for call in self.calls]


def geo_payload(
    name: str = "Москва",
    country: str = "Россия",
    latitude: float = 55.7558,
    longitude: float = 37.6173,
    timezone: str = "Europe/Moscow",
) -> dict[str, Any]:
    """Ответ geocoding-api.open-meteo.com/v1/search."""
    return {
        "results": [
            {
                "id": 524901,
                "name": name,
                "latitude": latitude,
                "longitude": longitude,
                "country": country,
                "country_code": "RU",
                "timezone": timezone,
                "population": 12500000,
            }
        ],
        "generationtime_ms": 0.4,
    }


def forecast_payload(
    days: int = 3,
    *,
    with_current: bool = True,
    with_daily: bool = True,
) -> dict[str, Any]:
    """Ответ api.open-meteo.com/v1/forecast в форме настоящего API."""
    dates = [(BASE_DATE + timedelta(days=i)).isoformat() for i in range(days)]
    payload: dict[str, Any] = {
        "latitude": 55.75,
        "longitude": 37.62,
        "timezone": "Europe/Moscow",
        "utc_offset_seconds": 10800,
    }
    if with_current:
        payload["current"] = {
            "time": "2026-12-21T13:30",
            "interval": 900,
            "temperature_2m": -4.2,
            "apparent_temperature": -8.1,
            "relative_humidity_2m": 78,
            "wind_speed_10m": 4.5,
            "weather_code": 3,
        }
    if with_daily:
        payload["daily"] = {
            "time": dates,
            "weather_code": [3, 71, 61, 0, 2, 45, 95][:days],
            "temperature_2m_max": [-1.0, -2.2, 0.4, 1.5, 2.0, 0.0, -3.0][:days],
            "temperature_2m_min": [-6.0, -7.5, -2.0, -3.0, -1.0, -4.0, -8.0][:days],
            "precipitation_probability_max": [20, 80, 60, 5, 10, 15, 90][:days],
            "sunrise": [f"{day}T08:50" for day in dates],
            "sunset": [f"{day}T16:00" for day in dates],
        }
    return payload


def make_session(
    days: int = 3,
    *,
    with_current: bool = True,
    with_daily: bool = True,
    geocode: Any = None,
    forecast: Any = None,
) -> FakeSession:
    if geocode is None:
        geocode = FakeResponse(geo_payload())
    if forecast is None:
        forecast = FakeResponse(
            forecast_payload(days, with_current=with_current, with_daily=with_daily)
        )
    return FakeSession(geocode=geocode, forecast=forecast)


def make_routing_session(days: int = 3) -> FakeSession:
    """Геокодер возвращает то имя, которое у него спросили (для тестов кэша)."""

    def geocode(params: dict[str, Any], timeout: Any) -> FakeResponse:
        return FakeResponse(geo_payload(name=params["name"]))

    return FakeSession(geocode=geocode, forecast=FakeResponse(forecast_payload(days)))


def sample_weather(days: int = 2) -> dict[str, Any]:
    """Настоящий результат get_weather на фейковой session (без кэша)."""
    return get_weather("Москва", days, session=make_session(days=days), use_cache=False)


def without_updated(data: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in data.items() if key != "updated"}


@pytest.fixture(autouse=True)
def isolated_weather(monkeypatch: pytest.MonkeyPatch):
    """Чистый кэш на каждый тест и запрет реальных сетевых вызовов."""
    weather.clear_cache()

    def deny(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("в тестах погоды запрещены реальные сетевые запросы")

    monkeypatch.setattr(weather.requests, "get", deny)
    monkeypatch.setattr(weather.requests.Session, "request", deny)
    yield
    weather.clear_cache()


# --------------------------------------------------------------------------- #
# описания кодов WMO
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("code", "contains"),
    [
        (0, "ясно"),
        (1, "ясно"),
        (2, "облачность"),
        (3, "облачно"),
        (45, "туман"),
        (48, "туман"),
        (51, "морось"),
        (53, "морось"),
        (55, "морось"),
        (56, "морось"),
        (57, "морось"),
        (61, "дождь"),
        (63, "дождь"),
        (65, "дождь"),
        (66, "дождь"),
        (67, "дождь"),
        (71, "снег"),
        (73, "снег"),
        (75, "снег"),
        (77, "снеж"),
        (80, "ливн"),
        (81, "ливн"),
        (82, "ливн"),
        (85, "снег"),
        (86, "снег"),
        (95, "гроза"),
        (96, "гроза"),
        (99, "гроза"),
    ],
)
def test_describe_code_known_wmo_codes_are_russian(code: int, contains: str) -> None:
    text = describe_code(code)
    assert text == WMO_DESCRIPTIONS[code]
    assert contains in text.lower()
    assert text == text.lower()
    assert text and not text.endswith(".")


def test_wmo_descriptions_table_is_complete_and_non_empty() -> None:
    assert len(WMO_DESCRIPTIONS) == 28
    assert all(
        isinstance(code, int) and isinstance(text, str) and text.strip()
        for code, text in WMO_DESCRIPTIONS.items()
    )
    for needle in ("ясно", "облачно", "дождь", "снег", "гроза", "туман", "морось"):
        assert any(needle in text for text in WMO_DESCRIPTIONS.values())


@pytest.mark.parametrize(
    "bad", [None, "", "abc", 12345, -1, 4.5, [3], {}, True, float("nan")]
)
def test_describe_code_unknown_input_returns_russian_fallback(bad: Any) -> None:
    assert describe_code(bad) == "неизвестно"


def test_describe_code_accepts_numeric_strings_and_floats() -> None:
    assert describe_code("61") == "небольшой дождь"
    assert describe_code(3.0) == "облачно"
    assert describe_code(" 95 ") == "гроза"


# --------------------------------------------------------------------------- #
# geocode_city
# --------------------------------------------------------------------------- #


def test_geocode_city_returns_contract_and_sends_expected_params() -> None:
    session = make_session()
    place = geocode_city("  Москва  ", session=session, timeout=3.5)
    assert place == {
        "name": "Москва",
        "country": "Россия",
        "latitude": 55.7558,
        "longitude": 37.6173,
        "timezone": "Europe/Moscow",
    }
    assert set(place) == {"name", "country", "latitude", "longitude", "timezone"}
    assert isinstance(place["latitude"], float) and isinstance(place["longitude"], float)
    assert session.calls == [
        {
            "url": GEOCODING_URL,
            "params": {"name": "Москва", "count": 1, "language": "ru", "format": "json"},
            "timeout": 3.5,
        }
    ]
    assert GEOCODING_URL == "https://geocoding-api.open-meteo.com/v1/search"


def test_geocode_city_default_timeout_is_8_seconds() -> None:
    session = make_session()
    geocode_city("Казань", session=session)
    assert session.calls[0]["timeout"] == 8.0


def test_geocode_city_strips_quotes_and_collapses_spaces() -> None:
    session = make_session()
    geocode_city("  «Санкт-Петербург»  ", session=session)
    assert session.calls[0]["params"]["name"] == "Санкт-Петербург"


def test_geocode_city_uses_optional_fields_fallbacks() -> None:
    session = FakeSession(
        FakeResponse({"results": [{"name": "Город", "latitude": 10, "longitude": 20}]})
    )
    place = geocode_city("Городок", session=session)
    assert place["name"] == "Город"
    assert place["country"] == ""
    assert place["timezone"] == "auto"
    assert place["latitude"] == 10.0 and place["longitude"] == 20.0


@pytest.mark.parametrize(
    "payload",
    [
        {"results": []},
        {"generationtime_ms": 0.2},
        {"results": None},
        {"results": "none"},
        {"results": {}},
    ],
)
def test_geocode_city_not_found_is_russian_error_and_city_is_not_logged(
    payload: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    session = FakeSession(FakeResponse(payload))
    with caplog.at_level(logging.DEBUG, logger="weather"):
        with pytest.raises(WeatherError) as excinfo:
            geocode_city("Атлантида", session=session)
    message = str(excinfo.value)
    assert "Атлантида" in message
    assert "не найден" in message
    assert "Атлантида" not in caplog.text
    assert session.urls == [GEOCODING_URL]


@pytest.mark.parametrize(
    "result",
    [
        {"name": "Город", "country": "Страна"},
        {"name": "Город", "latitude": 200.0, "longitude": 0.0},
        {"name": "Город", "latitude": "abc", "longitude": 5},
        "not-a-dict",
    ],
)
def test_geocode_city_incomplete_result_is_weather_error(result: Any) -> None:
    session = FakeSession(FakeResponse({"results": [result]}))
    with pytest.raises(WeatherError) as excinfo:
        geocode_city("Город", session=session)
    assert "неполные данные" in str(excinfo.value)


@pytest.mark.parametrize("blank", ["", "   ", "«»", "...", None])
def test_geocode_city_blank_is_rejected_without_network(blank: Any) -> None:
    session = FakeSession()
    with pytest.raises(WeatherError) as excinfo:
        geocode_city(blank, session=session)
    assert "не указан город" in str(excinfo.value)
    assert session.calls == []


@pytest.mark.parametrize("status", [500, 502, 503])
def test_geocode_city_http_5xx_is_russian_error_with_status(status: int) -> None:
    session = FakeSession(FakeResponse({}, status_code=status))
    with pytest.raises(WeatherError) as excinfo:
        geocode_city("Москва", session=session)
    message = str(excinfo.value)
    assert str(status) in message
    assert "недоступен" in message and "погод" in message


@pytest.mark.parametrize(
    ("status", "needle"), [(429, "ограничил"), (400, "отклонил"), (404, "отклонил")]
)
def test_geocode_city_other_http_errors_are_friendly(status: int, needle: str) -> None:
    session = FakeSession(FakeResponse({}, status_code=status))
    with pytest.raises(WeatherError) as excinfo:
        geocode_city("Москва", session=session)
    message = str(excinfo.value)
    assert str(status) in message and needle in message and "HTTP" in message


def test_geocode_city_timeout_is_wrapped_and_does_not_leak_details(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "https://geocoding-api.open-meteo.com/v1/search?name=Секретныйгород&token=top-secret"
    session = FakeSession(requests.Timeout(secret))
    with caplog.at_level(logging.DEBUG, logger="weather"):
        with pytest.raises(WeatherError) as excinfo:
            geocode_city("Секретныйгород", session=session)
    assert isinstance(excinfo.value, WeatherError)
    assert isinstance(excinfo.value.__cause__, requests.Timeout)
    message = str(excinfo.value)
    assert "связ" in message and "погод" in message
    assert "top-secret" not in message and "Секретныйгород" not in message
    assert "Timeout" in caplog.text
    assert "top-secret" not in caplog.text and "Секретныйгород" not in caplog.text


@pytest.mark.parametrize(
    "error",
    [
        requests.ConnectionError("boom"),
        requests.Timeout("slow"),
        TimeoutError("slow"),
        OSError("net down"),
    ],
)
def test_geocode_city_network_errors_become_weather_error(error: BaseException) -> None:
    session = FakeSession(error)
    with pytest.raises(WeatherError) as excinfo:
        geocode_city("Москва", session=session)
    message = str(excinfo.value)
    assert "boom" not in message and "slow" not in message and "net down" not in message
    assert isinstance(excinfo.value.__cause__, type(error))


@pytest.mark.parametrize(
    "error",
    [
        ValueError("bad json"),
        json.JSONDecodeError("Expecting value", "<html>secret</html>", 0),
        requests.exceptions.JSONDecodeError("Expecting value", "<html>secret</html>", 0),
    ],
)
def test_geocode_city_broken_json_is_wrapped(error: BaseException) -> None:
    session = FakeSession(FakeResponse(json_exc=error))
    with pytest.raises(WeatherError) as excinfo:
        geocode_city("Москва", session=session)
    message = str(excinfo.value)
    assert "некорректный ответ" in message
    assert "secret" not in message and "<html>" not in message


@pytest.mark.parametrize("payload", [[], "строка", 42, None])
def test_geocode_city_json_that_is_not_an_object_is_weather_error(payload: Any) -> None:
    session = FakeSession(FakeResponse(payload))
    with pytest.raises(WeatherError) as excinfo:
        geocode_city("Москва", session=session)
    assert "неожиданного формата" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# fetch_forecast
# --------------------------------------------------------------------------- #


def test_fetch_forecast_normalizes_contract_and_sends_expected_request() -> None:
    session = make_session(days=3)
    forecast = fetch_forecast(55.7558, 37.6173, 3, session=session, timeout=5.0)
    assert set(forecast) == {"current", "daily", "timezone", "updated"}
    assert session.urls == [FORECAST_URL]
    call = session.calls[0]
    assert call["timeout"] == 5.0
    params = call["params"]
    assert params["latitude"] == 55.7558 and params["longitude"] == 37.6173
    assert params["forecast_days"] == 3
    assert params["timezone"] == "auto"
    assert params["wind_speed_unit"] == "ms"
    assert set(params["current"].split(",")) == {
        "temperature_2m",
        "apparent_temperature",
        "relative_humidity_2m",
        "wind_speed_10m",
        "weather_code",
    }
    assert set(params["daily"].split(",")) == {
        "weather_code",
        "temperature_2m_max",
        "temperature_2m_min",
        "precipitation_probability_max",
        "sunrise",
        "sunset",
    }
    assert forecast["current"] == EXPECTED_CURRENT
    assert forecast["daily"][0] == EXPECTED_TODAY
    assert [day["date"] for day in forecast["daily"]] == [
        "2026-12-21",
        "2026-12-22",
        "2026-12-23",
    ]
    assert [day["description"] for day in forecast["daily"]] == [
        "облачно",
        "небольшой снег",
        "небольшой дождь",
    ]
    assert forecast["timezone"] == "Europe/Moscow"
    assert datetime.fromisoformat(forecast["updated"]).tzinfo is not None
    assert FORECAST_URL == "https://api.open-meteo.com/v1/forecast"


def test_fetch_forecast_default_timeout_is_8_seconds() -> None:
    session = make_session()
    fetch_forecast(55.75, 37.62, session=session)
    assert session.calls[0]["timeout"] == 8.0


@pytest.mark.parametrize(
    ("asked", "expected"),
    [(0, 1), (-10, 1), (1, 1), (3, 3), (7, 7), (8, 7), (999, 7), ("4", 4)],
)
def test_fetch_forecast_clamps_days_and_limits_daily(asked: Any, expected: int) -> None:
    session = make_session(days=7)
    forecast = fetch_forecast(55.75, 37.62, asked, session=session)
    assert session.calls[0]["params"]["forecast_days"] == expected
    assert len(forecast["daily"]) == expected


def test_fetch_forecast_returns_fewer_days_when_api_has_fewer() -> None:
    session = make_session(days=1)
    forecast = fetch_forecast(55.75, 37.62, 5, session=session)
    assert len(forecast["daily"]) == 1
    assert forecast["daily"][0]["date"] == "2026-12-21"


def test_fetch_forecast_tolerates_missing_or_short_daily_columns() -> None:
    payload = forecast_payload(days=2)
    payload["daily"]["precipitation_probability_max"] = [None]
    payload["daily"]["temperature_2m_min"] = []
    del payload["daily"]["sunrise"]
    payload["daily"]["weather_code"] = [None, 96]
    session = FakeSession(forecast=FakeResponse(payload))
    forecast = fetch_forecast(55.75, 37.62, 2, session=session)
    first, second = forecast["daily"]
    assert first["precipitation_probability"] is None
    assert first["tmin"] is None and first["tmax"] == -1.0
    assert first["sunrise"] == "" and first["sunset"] == "2026-12-21T16:00"
    assert first["code"] is None and first["description"] == "неизвестно"
    assert second["precipitation_probability"] is None
    assert second["code"] == 96
    assert second["description"] == "гроза с небольшим градом"


@pytest.mark.parametrize(("with_current", "with_daily"), [(False, True), (True, False)])
def test_fetch_forecast_missing_current_or_daily_is_weather_error(
    with_current: bool, with_daily: bool
) -> None:
    session = make_session(3, with_current=with_current, with_daily=with_daily)
    with pytest.raises(WeatherError) as excinfo:
        fetch_forecast(55.75, 37.62, 3, session=session)
    assert "неполные данные" in str(excinfo.value)


def test_fetch_forecast_empty_time_list_is_weather_error() -> None:
    payload = forecast_payload(days=2)
    payload["daily"]["time"] = []
    session = FakeSession(forecast=FakeResponse(payload))
    with pytest.raises(WeatherError) as excinfo:
        fetch_forecast(55.75, 37.62, 2, session=session)
    assert "неполные данные" in str(excinfo.value)


@pytest.mark.parametrize(
    ("lat", "lon"),
    [
        (None, 37.0),
        ("abc", 37.0),
        (91.0, 37.0),
        (-91.0, 37.0),
        (55.0, 181.0),
        (55.0, -181.0),
        (float("nan"), 37.0),
        (55.0, float("inf")),
    ],
)
def test_fetch_forecast_invalid_coordinates_do_not_hit_network(lat: Any, lon: Any) -> None:
    session = make_session()
    with pytest.raises(WeatherError) as excinfo:
        fetch_forecast(lat, lon, session=session)
    assert "координат" in str(excinfo.value)
    assert session.calls == []


def test_fetch_forecast_http_503_is_russian_error() -> None:
    session = FakeSession(forecast=FakeResponse({}, status_code=503))
    with pytest.raises(WeatherError) as excinfo:
        fetch_forecast(55.75, 37.62, session=session)
    assert "503" in str(excinfo.value) and "недоступен" in str(excinfo.value)


def test_fetch_forecast_network_timeout_and_broken_json_are_wrapped() -> None:
    session = FakeSession(forecast=requests.Timeout("t"))
    with pytest.raises(WeatherError) as excinfo:
        fetch_forecast(55.75, 37.62, session=session)
    assert isinstance(excinfo.value.__cause__, requests.Timeout)
    session = FakeSession(
        forecast=FakeResponse(json_exc=json.JSONDecodeError("bad", "x", 0))
    )
    with pytest.raises(WeatherError) as excinfo:
        fetch_forecast(55.75, 37.62, session=session)
    assert "некорректный ответ" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# get_weather: контракт результата
# --------------------------------------------------------------------------- #


def test_get_weather_success_contract() -> None:
    session = make_session(days=3)
    data = get_weather("Москва", 2, session=session, timeout=4.0)
    assert set(data) == {"city", "country", "current", "daily", "updated", "source"}
    assert data["city"] == "Москва" and data["country"] == "Россия"
    assert data["source"] == SOURCE == "open-meteo.com"
    assert data["current"] == EXPECTED_CURRENT
    assert set(data["current"]) == set(EXPECTED_CURRENT)
    assert data["daily"] == [EXPECTED_TODAY, EXPECTED_TOMORROW]
    assert len(data["daily"]) == 2
    assert set(data["daily"][0]) == set(EXPECTED_TODAY)
    assert set(data["daily"][1]) == set(EXPECTED_TOMORROW)
    updated = datetime.fromisoformat(data["updated"])
    assert updated.tzinfo is not None and "T" in data["updated"]
    assert session.urls == [GEOCODING_URL, FORECAST_URL]
    assert session.calls[0]["params"]["name"] == "Москва"
    assert session.calls[1]["params"]["latitude"] == 55.7558
    assert session.calls[1]["params"]["longitude"] == 37.6173
    assert session.calls[1]["params"]["forecast_days"] == 2
    assert [call["timeout"] for call in session.calls] == [4.0, 4.0]


def test_get_weather_defaults_to_moscow_for_empty_city() -> None:
    for city in ("", "   ", None):
        session = make_session(days=2)
        data = get_weather(city, session=session, use_cache=False)
        assert session.calls[0]["params"]["name"] == "Москва"
        assert DEFAULT_CITY == "Москва"
        assert data["city"] == "Москва"
        assert session.calls[1]["params"]["forecast_days"] == 2
        assert len(data["daily"]) == 2


def test_get_weather_default_days_is_two_and_timeout_is_8() -> None:
    session = make_session(days=3)
    data = get_weather("Москва", session=session)
    assert len(data["daily"]) == 2
    assert session.calls[1]["params"]["forecast_days"] == 2
    assert [call["timeout"] for call in session.calls] == [8.0, 8.0]


def test_get_weather_unknown_city_raises_and_skips_forecast() -> None:
    session = FakeSession(
        geocode=FakeResponse({"results": []}),
        forecast=FakeResponse(forecast_payload()),
    )
    with pytest.raises(WeatherError) as excinfo:
        get_weather("Атлантида", session=session)
    assert "Атлантида" in str(excinfo.value)
    assert "не найден" in str(excinfo.value)
    assert session.urls == [GEOCODING_URL]


@pytest.mark.parametrize(
    ("asked", "expected"),
    [(0, 1), (-5, 1), (1, 1), (2, 2), (7, 7), (99, 7)],
)
def test_get_weather_clamps_days(asked: Any, expected: int) -> None:
    session = make_session(days=7)
    data = get_weather("Москва", asked, session=session, use_cache=False)
    assert session.calls[1]["params"]["forecast_days"] == expected
    assert len(data["daily"]) == expected


def test_get_weather_non_numeric_days_falls_back_to_two() -> None:
    session = make_session(days=7)
    data = get_weather("Москва", None, session=session, use_cache=False)
    assert session.calls[1]["params"]["forecast_days"] == 2
    assert len(data["daily"]) == 2


def test_get_weather_clamps_days_before_cache_key() -> None:
    session = make_routing_session(days=7)
    first = get_weather("Москва", 0, session=session)
    assert len(session.calls) == 2
    second = get_weather("Москва", 1, session=session)
    assert len(session.calls) == 2
    assert second == first
    assert len(second["daily"]) == 1


# --------------------------------------------------------------------------- #
# get_weather: кэш
# --------------------------------------------------------------------------- #


def test_cache_hit_is_case_insensitive_and_keyed_by_city_and_days() -> None:
    clock = [1000.0]
    session = make_routing_session(days=7)

    def now() -> float:
        return clock[0]

    first = get_weather("Москва", 2, session=session, now_fn=now)
    assert len(session.calls) == 2

    second = get_weather("  москва  ", 2, session=session, now_fn=now)
    assert len(session.calls) == 2  # сеть не трогали
    assert second == first

    other_city = get_weather("Казань", 2, session=session, now_fn=now)
    assert len(session.calls) == 4
    assert other_city["city"] == "Казань"

    other_days = get_weather("Москва", 3, session=session, now_fn=now)
    assert len(session.calls) == 6
    assert len(other_days["daily"]) == 3

    cached_again = get_weather("МОСКВА", 2, session=session, now_fn=now)
    assert len(session.calls) == 6
    assert cached_again == first


def test_cache_works_with_default_monotonic_clock() -> None:
    session = make_routing_session(days=2)
    first = get_weather("Москва", 2, session=session)
    second = get_weather("Москва", 2, session=session)
    assert len(session.calls) == 2
    assert second == first


def test_use_cache_false_bypasses_cache_and_does_not_overwrite_it() -> None:
    clock = [1000.0]
    session = make_routing_session(days=3)

    def now() -> float:
        return clock[0]

    first = get_weather("Москва", 2, session=session, now_fn=now)
    assert len(session.calls) == 2

    fresh = get_weather("Москва", 2, session=session, now_fn=now, use_cache=False)
    assert len(session.calls) == 4  # обход кэша всегда идёт в сеть
    assert without_updated(fresh) == without_updated(first)

    cached = get_weather("Москва", 2, session=session, now_fn=now)
    assert len(session.calls) == 4  # use_cache=False не перезаписал кэш
    assert cached == first


def test_cache_expires_after_ttl_without_sleeping() -> None:
    clock = [500.0]
    session = make_routing_session(days=3)

    def now() -> float:
        return clock[0]

    first = get_weather("Москва", 2, session=session, now_fn=now)
    assert len(session.calls) == 2
    assert CACHE_TTL == 600

    clock[0] = 500.0 + CACHE_TTL - 1
    assert get_weather("Москва", 2, session=session, now_fn=now) == first
    assert len(session.calls) == 2

    clock[0] = 500.0 + CACHE_TTL  # ровно TTL секунд — запись уже истекла
    refreshed = get_weather("Москва", 2, session=session, now_fn=now)
    assert len(session.calls) == 4
    assert without_updated(refreshed) == without_updated(first)

    clock[0] = 500.0 + 2 * CACHE_TTL - 1
    assert get_weather("Москва", 2, session=session, now_fn=now) == refreshed
    assert len(session.calls) == 4


def test_cache_returns_independent_copies() -> None:
    session = make_routing_session(days=3)
    first = get_weather("Москва", 2, session=session)
    first["city"] = "Испорчено"
    first["current"]["temp"] = 999.0
    first["daily"].clear()
    first["daily"].append({"date": "2030-01-01"})
    second = get_weather("Москва", 2, session=session)
    assert len(session.calls) == 2
    assert second["city"] == "Москва"
    assert second["current"] == EXPECTED_CURRENT
    assert second["daily"] == [EXPECTED_TODAY, EXPECTED_TOMORROW]


def test_clear_cache_forces_new_request() -> None:
    session = make_routing_session(days=2)
    get_weather("Москва", 2, session=session)
    assert len(session.calls) == 2
    clear_cache()
    get_weather("Москва", 2, session=session)
    assert len(session.calls) == 4
    clear_cache()
    assert weather._CACHE == {}


def test_cache_is_thread_safe_under_concurrent_hits() -> None:
    session = make_routing_session(days=3)
    clock = [1000.0]

    def now() -> float:
        return clock[0]

    warm = get_weather("Москва", 2, session=session, now_fn=now)
    calls_before = len(session.calls)
    results: list[dict[str, Any]] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker(_index: int) -> None:
        try:
            data = get_weather("Москва", 2, session=session, now_fn=now)
            data["current"]["temp"] = -999.0  # каждый должен получить свою копию
            with lock:
                results.append(data)
        except BaseException as exc:  # noqa: BLE001 — фиксируем любую ошибку потока
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(24)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert errors == []
    assert len(results) == 24
    assert all(item["city"] == "Москва" for item in results)
    assert all(item["current"]["temp"] == -999.0 for item in results)
    assert len({id(item["current"]) for item in results}) == 24
    assert len(session.calls) == calls_before  # тёплый кэш читали без сети
    fresh = get_weather("Москва", 2, session=session, now_fn=now)
    assert fresh == warm


def test_concurrent_cold_cache_misses_do_not_corrupt_results() -> None:
    session = make_routing_session(days=3)
    barrier = threading.Barrier(8)
    errors: list[BaseException] = []

    def worker(_index: int) -> dict[str, Any] | None:
        try:
            barrier.wait(timeout=5)
            return get_weather("Москва", 2, session=session, now_fn=lambda: 1000.0)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(8)))
    assert errors == []
    assert all(isinstance(item, dict) for item in results)
    first = results[0]
    assert first is not None
    for item in results[1:]:
        assert item is not None
        assert without_updated(item) == without_updated(first)
    calls_after = len(session.calls)
    cached = get_weather("Москва", 2, session=session, now_fn=lambda: 1000.0)
    assert len(session.calls) == calls_after  # после гонки кэш заполнен
    assert without_updated(cached) == without_updated(first)


# --------------------------------------------------------------------------- #
# get_weather: ошибки сети/статуса/JSON не кэшируются и не логируют данные
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("stage", ["geocode", "forecast"])
def test_get_weather_http_500_is_russian_error_and_is_not_cached(stage: str) -> None:
    session = make_routing_session(days=3)
    setattr(session, stage, FakeResponse({}, status_code=500))
    with pytest.raises(WeatherError) as excinfo:
        get_weather("Москва", 2, session=session)
    message = str(excinfo.value)
    assert "500" in message and "недоступен" in message and "погод" in message
    # неудачу не кэшируем: после «починки» сервиса повторный вызов сходит в сеть
    setattr(
        session,
        stage,
        FakeResponse(geo_payload())
        if stage == "geocode"
        else FakeResponse(forecast_payload(days=3)),
    )
    data = get_weather("Москва", 2, session=session)
    assert data["city"] == "Москва" and len(data["daily"]) == 2
    assert len(session.calls) == (3 if stage == "geocode" else 4)


@pytest.mark.parametrize("stage", ["geocode", "forecast"])
def test_get_weather_request_exception_or_timeout_is_wrapped(stage: str) -> None:
    session = make_routing_session(days=3)
    setattr(session, stage, requests.Timeout("secret-url?token=abc"))
    with pytest.raises(WeatherError) as excinfo:
        get_weather("Москва", 2, session=session)
    assert isinstance(excinfo.value.__cause__, requests.Timeout)
    assert "связ" in str(excinfo.value)
    assert "secret-url" not in str(excinfo.value)
    assert len(session.calls) == (1 if stage == "geocode" else 2)


@pytest.mark.parametrize("stage", ["geocode", "forecast"])
def test_get_weather_broken_json_is_wrapped(stage: str) -> None:
    session = make_routing_session(days=3)
    setattr(
        session,
        stage,
        FakeResponse(json_exc=json.JSONDecodeError("Expecting value", "secret-html", 0)),
    )
    with pytest.raises(WeatherError) as excinfo:
        get_weather("Москва", 2, session=session)
    assert "некорректный ответ" in str(excinfo.value)
    assert "secret-html" not in str(excinfo.value)


def test_get_weather_errors_never_log_city_coordinates_or_raw_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = (
        "https://api.open-meteo.com/v1/forecast?"
        "latitude=55.7558&longitude=37.6173&token=top-secret"
    )
    session = FakeSession(
        geocode=FakeResponse(geo_payload()),
        forecast=requests.ConnectionError(secret),
    )
    with caplog.at_level(logging.DEBUG, logger="weather"):
        with pytest.raises(WeatherError) as excinfo:
            get_weather("Секретныйгород", 2, session=session)
    assert "ConnectionError" in caplog.text  # логируется только тип ошибки
    for leaked in ("Секретныйгород", "55.7558", "37.6173", "top-secret"):
        assert leaked not in caplog.text
        assert leaked not in str(excinfo.value)


# --------------------------------------------------------------------------- #
# format_weather
# --------------------------------------------------------------------------- #


def test_format_weather_exact_two_day_forecast() -> None:
    data = sample_weather(2)
    text = format_weather(data)
    assert text == EXPECTED_TEXT_TWO_DAYS
    assert sentence_count(text) == 4


def test_format_weather_contains_key_values_and_is_voice_friendly() -> None:
    text = format_weather(sample_weather(2))
    lower = text.lower()
    assert "Москва" in text
    assert "сейчас" in lower
    assert "-4°" in text and "-8°" in text
    assert "ощущается как" in lower
    assert "облачно" in lower
    assert "влажность 78%" in lower
    assert "ветер 4,5 м/с" in lower
    assert "сегодня, 21.12" in lower and "завтра, 22.12" in lower
    assert "от -6° до -1°" in text and "от -8° до -2°" in text
    assert "небольшой снег" in lower
    assert "осадков 20%" in lower and "осадков 80%" in lower
    assert "None" not in text and "  " not in text
    assert 2 <= sentence_count(text) <= 5


def test_format_weather_single_day_has_today_but_no_tomorrow() -> None:
    text = format_weather(sample_weather(1))
    assert "Сегодня, 21.12" in text
    assert "Завтра" not in text and "Далее" not in text
    assert 2 <= sentence_count(text) <= 5


def test_format_weather_full_week_is_still_compact() -> None:
    data = sample_weather(7)
    text = format_weather(data)
    assert len(data["daily"]) == 7
    for day in data["daily"]:
        _, month, day_of_month = day["date"].split("-")
        assert f"{day_of_month}.{month}" in text
    assert "Сегодня" in text and "Завтра" in text and "Далее" in text
    assert "гроза" in text.lower()
    assert text.count("Далее") == 1
    assert 2 <= sentence_count(text) <= 5


def test_format_weather_handles_missing_and_partial_values_without_none() -> None:
    data: dict[str, Any] = {
        "city": "Москва",
        "country": "Россия",
        "current": {
            "temp": 0.4,
            "feels_like": None,
            "humidity": None,
            "wind_speed": 0.0,
            "description": "",
            "code": None,
            "time": "",
        },
        "daily": [
            {
                "date": "2026-12-21",
                "description": "",
                "code": None,
                "tmin": None,
                "tmax": 2.0,
                "precipitation_probability": None,
                "sunrise": "",
                "sunset": "",
            },
            {
                "date": "2026-12-22",
                "description": None,
                "code": 61,
                "tmin": -3.0,
                "tmax": None,
                "precipitation_probability": 55,
                "sunrise": "",
                "sunset": "",
            },
        ],
        "updated": "2026-12-21T13:30:00+03:00",
        "source": "open-meteo.com",
    }
    text = format_weather(data)
    lower = text.lower()
    assert "None" not in text and "неизвестно" not in lower
    assert "Москва: сейчас 0°." in text
    assert "ощущается" not in lower and "влажность" not in lower
    assert "ветер 0 м/с" in lower
    assert "Сегодня, 21.12: до 2°." in text
    assert "Завтра, 22.12: от -3°, небольшой дождь, вероятность осадков 55%." in text
    assert 2 <= sentence_count(text) <= 5


def test_format_weather_works_without_daily() -> None:
    data: dict[str, Any] = {
        "city": "Казань",
        "current": {
            "temp": -12.6,
            "feels_like": -17.0,
            "humidity": 84,
            "wind_speed": 3.0,
            "description": "снег",
            "code": 73,
            "time": "",
        },
        "daily": [],
    }
    text = format_weather(data)
    assert text == (
        "Казань: сейчас -13°, ощущается как -17°, снег. "
        "Влажность 84%, ветер 3 м/с."
    )
    assert 2 <= sentence_count(text) <= 5


def test_format_weather_without_current_still_names_city_and_day() -> None:
    data: dict[str, Any] = {
        "city": "Казань",
        "country": "Россия",
        "current": {},
        "daily": [
            {
                "date": "2026-12-21",
                "description": "ясно",
                "code": 0,
                "tmin": -10.0,
                "tmax": -4.0,
                "precipitation_probability": 0,
                "sunrise": "",
                "sunset": "",
            }
        ],
        "updated": "2026-12-21T13:30:00+03:00",
        "source": "open-meteo.com",
    }
    text = format_weather(data)
    assert text == (
        "Погода: Казань. Сегодня, 21.12: от -10° до -4°, ясно, "
        "вероятность осадков 0%."
    )
    assert 2 <= sentence_count(text) <= 5


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (-4.2, "-4°"),
        (-0.4, "0°"),
        (0.4, "0°"),
        (2.5, "3°"),
        (-2.5, "-3°"),
        (15.0, "15°"),
    ],
)
def test_format_weather_temperature_rounding_is_voice_friendly(
    value: float, expected: str
) -> None:
    data: dict[str, Any] = {"city": "", "current": {"temp": value}, "daily": []}
    assert expected in format_weather(data)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        "Москва",
        42,
        {},
        {"city": "Москва"},
        {"city": "Москва", "current": {}, "daily": [{}]},
    ],
)
def test_format_weather_requires_weather_data(bad: Any) -> None:
    with pytest.raises(WeatherError):
        format_weather(bad)


# --------------------------------------------------------------------------- #
# weather_answer и публичные имена
# --------------------------------------------------------------------------- #


def test_weather_answer_returns_formatted_forecast_and_forwards_kwargs() -> None:
    session = make_session(days=3)
    text = weather_answer("Москва", 2, session=session, timeout=6.5)
    assert text == EXPECTED_TEXT_TWO_DAYS
    assert len(session.calls) == 2
    assert [call["timeout"] for call in session.calls] == [6.5, 6.5]
    assert session.calls[1]["params"]["forecast_days"] == 2


def test_weather_answer_days_one_has_no_tomorrow() -> None:
    session = make_session(days=1)
    text = weather_answer("Москва", 1, session=session)
    assert "Сегодня" in text and "Завтра" not in text


def test_weather_answer_propagates_weather_error() -> None:
    session = FakeSession(geocode=FakeResponse({"results": []}))
    with pytest.raises(WeatherError):
        weather_answer("Атлантида", session=session)


def test_public_api_names_exist_and_weather_error_is_runtime_error() -> None:
    assert issubclass(WeatherError, RuntimeError)
    for name in (
        "WeatherError",
        "WMO_DESCRIPTIONS",
        "describe_code",
        "geocode_city",
        "fetch_forecast",
        "get_weather",
        "format_weather",
        "weather_answer",
        "best_window",
        "window_answer",
        "sun_times",
        "sun_answer",
        "clear_cache",
    ):
        assert hasattr(weather, name), name


# --------------------------------------------------------------------------- #
# погодные окна: best_window / window_answer
# --------------------------------------------------------------------------- #

MSK = timezone(timedelta(hours=3))


def hourly_payload(
    days: int = 3,
    *,
    start: datetime | None = None,
    code: int = 1,
    prob: int = 10,
    precip: float = 0.0,
    utc_offset_seconds: int | None = 10800,
    timezone_name: str = "Europe/Moscow",
) -> dict[str, Any]:
    """Ответ Open-Meteo с почасовым прогнозом (по умолчанию всё сухо и ясно)."""
    first = start or datetime(2026, 12, 21, 0, 0)
    times = [
        (first + timedelta(hours=index)).strftime("%Y-%m-%dT%H:%M")
        for index in range(days * 24)
    ]
    payload: dict[str, Any] = {
        "latitude": 55.75,
        "longitude": 37.62,
        "timezone": timezone_name,
        "hourly": {
            "time": times,
            "temperature_2m": [0.0] * len(times),
            "precipitation_probability": [prob] * len(times),
            "precipitation": [precip] * len(times),
            "weather_code": [code] * len(times),
        },
    }
    if utc_offset_seconds is not None:
        payload["utc_offset_seconds"] = utc_offset_seconds
    return payload


def set_hour(
    payload: dict[str, Any], day_index: int, hour: int, **values: Any
) -> None:
    """Поменять значения конкретного часа в hourly-заготовке."""
    index = day_index * 24 + hour
    for key, value in values.items():
        payload["hourly"][key][index] = value


def msk_epoch(day: date | datetime, hour: int = 0, minute: int = 0) -> float:
    """Unix-время для московского локального момента (для now_fn в тестах)."""
    if isinstance(day, datetime):
        day = day.date()
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=MSK).timestamp()


def hourly_session(
    payload: dict[str, Any] | None = None, *, city: str = "Москва"
) -> FakeSession:
    """Фейковая session: геокодер и почасовой прогноз."""
    payload = payload if payload is not None else hourly_payload()

    def geocode(params: dict[str, Any], timeout: Any) -> FakeResponse:
        return FakeResponse(geo_payload(name=city))

    return FakeSession(geocode=geocode, forecast=FakeResponse(payload))


def test_best_window_finds_first_dry_daylight_window_and_sends_request() -> None:
    session = hourly_session()
    result = best_window(
        "Москва",
        hours=3,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 7, 0),
    )
    assert result == {
        "city": "Москва",
        "start": "2026-12-21T08:00",
        "end": "2026-12-21T11:00",
        "hours": 3,
        "description": "преимущественно ясно",
        "max_precipitation_probability": 10,
    }
    assert session.urls == [GEOCODING_URL, FORECAST_URL]
    assert session.calls[0]["params"]["name"] == "Москва"
    params = session.calls[1]["params"]
    assert params["latitude"] == 55.7558 and params["longitude"] == 37.6173
    assert params["timezone"] == "auto"
    assert params["forecast_days"] == 3
    assert set(params["hourly"].split(",")) == {
        "temperature_2m",
        "precipitation_probability",
        "precipitation",
        "weather_code",
    }
    assert [call["timeout"] for call in session.calls] == [8.0, 8.0]


def test_best_window_skips_past_hours_and_starts_at_next_full_hour() -> None:
    session = hourly_session()

    def at(hour: int, minute: int = 0) -> str:
        result = best_window(
            "Москва",
            hours=3,
            session=session,
            now_fn=lambda: msk_epoch(date(2026, 12, 21), hour, minute),
            use_cache=False,
        )
        assert result is not None
        return result["start"]

    assert at(13, 30) == "2026-12-21T14:00"
    assert at(14, 0) == "2026-12-21T14:00"
    assert at(13, 0) == "2026-12-21T13:00"
    # в 20:30 на сегодня светлого времени уже не остаётся — окно завтра
    late = best_window(
        "Москва",
        hours=3,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 20, 30),
        use_cache=False,
    )
    assert late is not None
    assert late["start"] == "2026-12-22T08:00"
    assert late["end"] == "2026-12-22T11:00"


def test_best_window_respects_daylight_boundaries_08_to_21() -> None:
    session = hourly_session()

    def at(hour: int, hours: int = 2) -> dict[str, Any] | None:
        return best_window(
            "Москва",
            hours=hours,
            session=session,
            now_fn=lambda: msk_epoch(date(2026, 12, 21), hour, 0),
            use_cache=False,
        )

    early = at(7)
    assert early is not None
    assert early["start"] == "2026-12-21T08:00" and early["end"] == "2026-12-21T10:00"
    evening = at(19)
    assert evening is not None
    assert evening["start"] == "2026-12-21T19:00" and evening["end"] == "2026-12-21T21:00"
    # с 20:00 два часа до 22:00 уже не помещаются в светлое окно до 21:00
    too_late = at(20)
    assert too_late is not None
    assert too_late["start"] == "2026-12-22T08:00"
    assert at(21) is not None and at(21)["start"] == "2026-12-22T08:00"  # type: ignore[index]


@pytest.mark.parametrize("wet_code", [51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77, 80, 81, 82, 85, 86, 95, 96, 99])
def test_best_window_skips_wet_wmo_codes(wet_code: int) -> None:
    payload = hourly_payload()
    set_hour(payload, 0, 8, weather_code=wet_code)
    session = hourly_session(payload)
    result = best_window(
        "Москва",
        hours=1,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 7, 0),
        use_cache=False,
    )
    assert result is not None
    assert result["start"] == "2026-12-21T09:00"


@pytest.mark.parametrize("dry_code", [0, 1, 2, 3, 45, 48])
def test_best_window_allows_dry_wmo_codes(dry_code: int) -> None:
    payload = hourly_payload()
    set_hour(payload, 0, 8, weather_code=dry_code)
    session = hourly_session(payload)
    result = best_window(
        "Москва",
        hours=1,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 7, 0),
        use_cache=False,
    )
    assert result is not None
    assert result["start"] == "2026-12-21T08:00"


def test_wet_wmo_codes_table_matches_contract() -> None:
    expected = set(range(51, 68)) | set(range(71, 78)) | set(range(80, 87)) | set(range(95, 100))
    assert set(weather.WET_WMO_CODES) == expected
    assert weather.DRY_PROBABILITY_LIMIT == 40
    assert weather.DRY_PRECIPITATION_LIMIT == 0.2


@pytest.mark.parametrize(
    ("prob", "expected_start"),
    [
        (0, "2026-12-21T08:00"),
        (39, "2026-12-21T08:00"),
        (40, "2026-12-21T09:00"),
        (41, "2026-12-21T09:00"),
        (100, "2026-12-21T09:00"),
    ],
)
def test_best_window_probability_boundary_is_strictly_under_40(
    prob: int, expected_start: str
) -> None:
    payload = hourly_payload()
    set_hour(payload, 0, 8, precipitation_probability=prob)
    session = hourly_session(payload)
    result = best_window(
        "Москва",
        hours=1,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 7, 0),
        use_cache=False,
    )
    assert result is not None and result["start"] == expected_start


@pytest.mark.parametrize(
    ("precip", "expected_start"),
    [(0.0, "2026-12-21T08:00"), (0.2, "2026-12-21T08:00"), (0.3, "2026-12-21T09:00"), (5.0, "2026-12-21T09:00")],
)
def test_best_window_precipitation_limit(precip: float, expected_start: str) -> None:
    payload = hourly_payload()
    set_hour(payload, 0, 8, precipitation=precip)
    session = hourly_session(payload)
    result = best_window(
        "Москва",
        hours=1,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 7, 0),
        use_cache=False,
    )
    assert result is not None and result["start"] == expected_start


@pytest.mark.parametrize(
    ("field", "expected_start"),
    [
        ("precipitation_probability", "2026-12-21T09:00"),
        ("weather_code", "2026-12-21T09:00"),
        ("precipitation", "2026-12-21T08:00"),  # None в осадках не запрещает час
    ],
)
def test_best_window_missing_values_are_handled_conservatively(
    field: str, expected_start: str
) -> None:
    payload = hourly_payload()
    payload["hourly"][field][8] = None
    session = hourly_session(payload)
    result = best_window(
        "Москва",
        hours=1,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 7, 0),
        use_cache=False,
    )
    assert result is not None and result["start"] == expected_start


def test_best_window_requires_continuous_hours() -> None:
    payload = hourly_payload()
    set_hour(payload, 0, 10, weather_code=61)  # мокро в 10:00 — разрывает окно
    session = hourly_session(payload)
    two = best_window(
        "Москва",
        hours=2,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 7, 0),
        use_cache=False,
    )
    assert two is not None and (two["start"], two["end"]) == (
        "2026-12-21T08:00",
        "2026-12-21T10:00",
    )
    three = best_window(
        "Москва",
        hours=3,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 7, 0),
        use_cache=False,
    )
    assert three is not None and three["start"] == "2026-12-21T11:00"


def test_best_window_returns_none_when_all_hours_are_wet_or_dark() -> None:
    wet_day = hourly_payload(prob=80)
    session = hourly_session(wet_day)
    now = lambda: msk_epoch(date(2026, 12, 21), 7, 0)
    assert (
        best_window("Москва", hours=1, session=session, now_fn=now, use_cache=False)
        is None
    )

    # дождь только в светлое время, ночью сухо — окна всё равно нет
    night_dry = hourly_payload(prob=80)
    for day_index in range(3):
        for hour in list(range(0, 8)) + list(range(21, 24)):
            set_hour(night_dry, day_index, hour, precipitation_probability=0)
    session = hourly_session(night_dry)
    assert (
        best_window("Москва", hours=1, session=session, now_fn=now, use_cache=False)
        is None
    )

    # один сухой час есть, но на два часа подряд не хватает
    single = hourly_payload(prob=80)
    set_hour(single, 0, 12, precipitation_probability=10)
    session = hourly_session(single)
    assert (
        best_window("Москва", hours=2, session=session, now_fn=now, use_cache=False)
        is None
    )


@pytest.mark.parametrize(
    ("asked", "expected"),
    [
        (0, 1),
        (-4, 1),
        (1, 1),
        (4, 4),
        (8, 8),
        (9, 8),
        (100, 8),
        ("5", 5),
        ("abc", 3),
        (None, 3),
    ],
)
def test_best_window_clamps_hours_to_1_8(asked: Any, expected: int) -> None:
    session = hourly_session()
    result = best_window(
        "Москва",
        hours=asked,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 7, 0),
        use_cache=False,
    )
    assert result is not None
    assert result["hours"] == expected
    start = datetime.fromisoformat(result["start"])
    end = datetime.fromisoformat(result["end"])
    assert start == datetime(2026, 12, 21, 8, 0)
    assert end - start == timedelta(hours=expected)
    assert session.calls[1]["params"]["forecast_days"] == 3


def test_best_window_description_is_most_frequent_code_and_max_probability() -> None:
    payload = hourly_payload()
    set_hour(payload, 0, 8, weather_code=3, precipitation_probability=10)
    set_hour(payload, 0, 9, weather_code=3, precipitation_probability=20)
    set_hour(payload, 0, 10, weather_code=2, precipitation_probability=30)
    set_hour(payload, 0, 15, precipitation_probability=39)  # уже вне окна
    session = hourly_session(payload)
    result = best_window(
        "Москва",
        hours=3,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 7, 0),
        use_cache=False,
    )
    assert result is not None
    assert result["description"] == "облачно"  # код 3 встретился дважды
    assert result["max_precipitation_probability"] == 30


def test_best_window_description_tie_takes_earliest_code() -> None:
    payload = hourly_payload()
    set_hour(payload, 0, 8, weather_code=1)
    set_hour(payload, 0, 9, weather_code=2)
    session = hourly_session(payload)
    result = best_window(
        "Москва",
        hours=2,
        session=session,
        now_fn=lambda: msk_epoch(date(2026, 12, 21), 7, 0),
        use_cache=False,
    )
    assert result is not None
    assert result["description"] == "преимущественно ясно"
    assert result["max_precipitation_probability"] == 10


def test_best_window_city_default_and_custom_geocoding() -> None:
    session = hourly_session(city="Казань")
    now = lambda: msk_epoch(date(2026, 12, 21), 7, 0)
    result = best_window("Казань", hours=3, session=session, now_fn=now, use_cache=False)
    assert result is not None and result["city"] == "Казань"
    assert session.calls[0]["params"]["name"] == "Казань"

    empty_session = hourly_session(city="Москва")
    result = best_window("   ", hours=3, session=empty_session, now_fn=now, use_cache=False)
    assert result is not None and result["city"] == "Москва"
    assert empty_session.calls[0]["params"]["name"] == "Москва"


def test_best_window_cache_hit_casefold_different_hours_and_bypass() -> None:
    clock = [msk_epoch(date(2026, 12, 21), 7, 0)]
    session = hourly_session()

    def now() -> float:
        return clock[0]

    first = best_window("Москва", hours=3, session=session, now_fn=now)
    assert len(session.calls) == 2

    second = best_window("  москва  ", hours=3, session=session, now_fn=now)
    assert len(session.calls) == 2  # сеть не трогали
    assert second == first

    other_hours = best_window("Москва", hours=2, session=session, now_fn=now)
    assert len(session.calls) == 4
    assert other_hours is not None and other_hours["hours"] == 2

    fresh = best_window("Москва", hours=3, session=session, now_fn=now, use_cache=False)
    assert len(session.calls) == 6
    assert fresh == first

    cached = best_window("Москва", hours=3, session=session, now_fn=now)
    assert len(session.calls) == 6  # use_cache=False не перезаписал кэш
    assert cached == first


def test_best_window_cache_expires_after_ttl_without_sleeping() -> None:
    clock = [msk_epoch(date(2026, 12, 21), 7, 0)]
    session = hourly_session()

    def now() -> float:
        return clock[0]

    first = best_window("Москва", hours=3, session=session, now_fn=now)
    assert first is not None and len(session.calls) == 2
    clock[0] += CACHE_TTL - 1
    assert best_window("Москва", hours=3, session=session, now_fn=now) == first
    assert len(session.calls) == 2
    clock[0] += 1  # ровно TTL — запись истекла
    again = best_window("Москва", hours=3, session=session, now_fn=now)
    assert len(session.calls) == 4
    assert again == first


def test_best_window_caches_none_and_clear_cache_resets_it() -> None:
    clock = [msk_epoch(date(2026, 12, 21), 7, 0)]
    session = hourly_session(hourly_payload(prob=90))

    def now() -> float:
        return clock[0]

    assert best_window("Москва", hours=3, session=session, now_fn=now) is None
    assert len(session.calls) == 2
    assert best_window("Москва", hours=3, session=session, now_fn=now) is None
    assert len(session.calls) == 2  # None тоже кэшируется
    clear_cache()
    assert best_window("Москва", hours=3, session=session, now_fn=now) is None
    assert len(session.calls) == 4


def test_best_window_http_error_is_weather_error_and_not_cached() -> None:
    clock = [msk_epoch(date(2026, 12, 21), 7, 0)]
    session = hourly_session()
    session.forecast = FakeResponse({}, status_code=500)
    with pytest.raises(WeatherError) as excinfo:
        best_window("Москва", hours=3, session=session, now_fn=lambda: clock[0])
    assert "500" in str(excinfo.value) and "недоступен" in str(excinfo.value)
    assert len(session.calls) == 2

    session.forecast = FakeResponse(hourly_payload())
    result = best_window("Москва", hours=3, session=session, now_fn=lambda: clock[0])
    assert result is not None and result["start"] == "2026-12-21T08:00"
    assert len(session.calls) == 4


def test_best_window_network_timeout_geocode_and_broken_json_errors() -> None:
    now = lambda: msk_epoch(date(2026, 12, 21), 7, 0)

    session = hourly_session()
    session.geocode = requests.Timeout("secret-url")
    with pytest.raises(WeatherError) as excinfo:
        best_window("Москва", hours=3, session=session, now_fn=now)
    assert isinstance(excinfo.value.__cause__, requests.Timeout)
    assert "связ" in str(excinfo.value) and "secret-url" not in str(excinfo.value)
    assert len(session.calls) == 1

    session = hourly_session()
    session.forecast = FakeResponse(json_exc=json.JSONDecodeError("bad", "x", 0))
    with pytest.raises(WeatherError) as excinfo:
        best_window("Москва", hours=3, session=session, now_fn=now)
    assert "некорректный ответ" in str(excinfo.value)


def test_best_window_unknown_city_and_incomplete_hourly_payload() -> None:
    now = lambda: msk_epoch(date(2026, 12, 21), 7, 0)
    session = hourly_session()
    session.geocode = FakeResponse({"results": []})
    with pytest.raises(WeatherError) as excinfo:
        best_window("Атлантида", hours=3, session=session, now_fn=now)
    assert "не найден" in str(excinfo.value)
    assert session.urls == [GEOCODING_URL]

    for payload in ({}, {"hourly": {}}, {"hourly": {"time": []}}):
        session = hourly_session(payload)
        with pytest.raises(WeatherError) as excinfo:
            best_window("Москва", hours=3, session=session, now_fn=now)
        assert "неполные данные" in str(excinfo.value)


def test_window_answer_exact_phrase_for_today(monkeypatch: pytest.MonkeyPatch) -> None:
    today = date.today()
    result = {
        "city": "Москва",
        "start": f"{today.isoformat()}T14:00",
        "end": f"{today.isoformat()}T17:00",
        "hours": 3,
        "description": "облачно",
        "max_precipitation_probability": 20,
    }
    calls: list[tuple[str, int, dict[str, Any]]] = []

    def fake(city: str = "", *, hours: int = 3, **kwargs: Any) -> dict[str, Any]:
        calls.append((city, hours, kwargs))
        return result

    monkeypatch.setattr(weather, "best_window", fake)
    text = window_answer("Москва", 3)
    assert text == (
        "В Москве лучшее окно для прогулки: с 14:00 до 17:00, облачно, "
        "вероятность осадков до 20%."
    )
    assert calls == [("Москва", 3, {})]


@pytest.mark.parametrize(
    ("hours", "expected"),
    [
        (1, "В ближайшие дни сухого окна на 1 час не нашлось."),
        (3, "В ближайшие дни сухого окна на 3 часа не нашлось."),
        (5, "В ближайшие дни сухого окна на 5 часов не нашлось."),
        (8, "В ближайшие дни сухого окна на 8 часов не нашлось."),
        (9, "В ближайшие дни сухого окна на 8 часов не нашлось."),
        (0, "В ближайшие дни сухого окна на 1 час не нашлось."),
    ],
)
def test_window_answer_no_window_phrase_plural_and_clamp(
    hours: int, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(weather, "best_window", lambda *args, **kwargs: None)
    assert window_answer("Москва", hours) == expected


def test_window_answer_no_window_for_custom_city(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(weather, "best_window", lambda *args, **kwargs: None)
    assert window_answer("Казань", 3) == (
        "В ближайшие дни в городе Казань сухого окна на 3 часа не нашлось."
    )


def test_window_answer_tomorrow_and_future_day_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    today = date.today()
    tomorrow = today + timedelta(days=1)
    result: dict[str, Any] = {
        "city": "Москва",
        "start": f"{tomorrow.isoformat()}T10:00",
        "end": f"{tomorrow.isoformat()}T13:00",
        "hours": 3,
        "description": "ясно",
        "max_precipitation_probability": 5,
    }
    monkeypatch.setattr(weather, "best_window", lambda *args, **kwargs: result)
    assert window_answer("Москва", 3) == (
        f"В Москве лучшее окно для прогулки: завтра, {tomorrow:%d.%m}, "
        "с 10:00 до 13:00, ясно, вероятность осадков до 5%."
    )
    later = today + timedelta(days=5)
    later_label = f"{later:%d.%m}" if later.year == today.year else f"{later:%d.%m.%Y}"
    result["start"] = f"{later.isoformat()}T11:00"
    result["end"] = f"{later.isoformat()}T14:00"
    text = window_answer("Москва", 3)
    assert f"{later_label}, с 11:00 до 14:00" in text
    assert text.endswith("ясно, вероятность осадков до 5%.")


def test_window_answer_cross_midnight_window_is_readable(monkeypatch: pytest.MonkeyPatch) -> None:
    today = date.today()
    tomorrow = today + timedelta(days=1)
    result = {
        "city": "Москва",
        "start": f"{today.isoformat()}T23:00",
        "end": f"{tomorrow.isoformat()}T01:00",
        "hours": 2,
        "description": "ясно",
        "max_precipitation_probability": 5,
    }
    monkeypatch.setattr(weather, "best_window", lambda *args, **kwargs: result)
    text = window_answer("Москва", 2)
    assert "с 23:00" in text and "до 01:00 завтра" in text
    assert "ясно" in text and "до 5%" in text


def test_window_answer_forwards_kwargs_and_uses_geocoded_city_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake(city: str = "", *, hours: int = 3, **kwargs: Any) -> dict[str, Any]:
        seen["city"] = city
        seen["hours"] = hours
        seen["kwargs"] = kwargs
        return {
            "city": "Казань",
            "start": "2026-12-21T10:00",
            "end": "2026-12-21T13:00",
            "hours": 2,
            "description": "облачно",
            "max_precipitation_probability": 15,
        }

    monkeypatch.setattr(weather, "best_window", fake)
    token = object()
    text = window_answer("Казань", 2, session=token, timeout=4.5, use_cache=False, now_fn=lambda: 1.0)
    assert text.startswith("В городе Казань лучшее окно для прогулки: ")
    assert "облачно" in text and "до 15%" in text
    assert seen["city"] == "Казань" and seen["hours"] == 2
    assert seen["kwargs"]["session"] is token
    assert seen["kwargs"]["timeout"] == 4.5 and seen["kwargs"]["use_cache"] is False
    assert callable(seen["kwargs"]["now_fn"])


def test_window_answer_propagates_weather_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise WeatherError("нет связи с сервисом погоды")

    monkeypatch.setattr(weather, "best_window", boom)
    with pytest.raises(WeatherError):
        window_answer("Москва", 3)


def test_window_answer_end_to_end_with_fake_hourly_session() -> None:
    today = date.today()
    start = datetime(today.year, today.month, today.day, 0, 0)
    session = hourly_session(hourly_payload(days=3, start=start))
    text = window_answer(
        "Москва", 3, session=session, now_fn=lambda: msk_epoch(today, 7, 0)
    )
    assert text == (
        "В Москве лучшее окно для прогулки: с 08:00 до 11:00, "
        "преимущественно ясно, вероятность осадков до 10%."
    )
    assert len(session.calls) == 2


# --------------------------------------------------------------------------- #
# восход, закат и долгота дня: sun_times / sun_answer
# --------------------------------------------------------------------------- #


def sun_payload(
    *,
    date_text: str = "2026-12-21",
    sunrise: str = "2026-12-21T08:57",
    sunset: str = "2026-12-21T15:57",
    daylight: Any = 25194.63,
) -> dict[str, Any]:
    """Ответ Open-Meteo с daily=sunrise,sunset,daylight_duration."""
    return {
        "latitude": 55.75,
        "longitude": 37.62,
        "timezone": "Europe/Moscow",
        "utc_offset_seconds": 10800,
        "daily": {
            "time": [date_text],
            "sunrise": [sunrise],
            "sunset": [sunset],
            "daylight_duration": [daylight],
        },
    }


def sun_session(city: str = "Москва", payload: dict[str, Any] | None = None) -> FakeSession:
    def geocode(params: dict[str, Any], timeout: Any) -> FakeResponse:
        return FakeResponse(geo_payload(name=city))

    return FakeSession(
        geocode=geocode,
        forecast=FakeResponse(payload if payload is not None else sun_payload()),
    )


def test_sun_times_returns_contract_and_sends_expected_request() -> None:
    session = sun_session()
    result = weather.sun_times("Москва", session=session, timeout=4.0)
    assert result == {
        "city": "Москва",
        "date": "2026-12-21",
        "sunrise": "2026-12-21T08:57",
        "sunset": "2026-12-21T15:57",
        "daylight_seconds": 25195,
    }
    assert set(result) == {"city", "date", "sunrise", "sunset", "daylight_seconds"}
    assert session.urls == [GEOCODING_URL, FORECAST_URL]
    assert session.calls[0]["params"]["name"] == "Москва"
    params = session.calls[1]["params"]
    assert params["latitude"] == 55.7558 and params["longitude"] == 37.6173
    assert params["timezone"] == "auto"
    assert params["forecast_days"] == 1
    assert set(params["daily"].split(",")) == {"sunrise", "sunset", "daylight_duration"}
    assert [call["timeout"] for call in session.calls] == [4.0, 4.0]


def test_sun_times_empty_city_defaults_to_moscow_and_default_timeout() -> None:
    session = sun_session()
    result = weather.sun_times("   ", session=session)
    assert result["city"] == "Москва"
    assert session.calls[0]["params"]["name"] == "Москва"
    assert [call["timeout"] for call in session.calls] == [8.0, 8.0]


def test_sun_times_cache_hit_casefold_bypass_and_ttl_without_sleep() -> None:
    clock = [1000.0]
    session = sun_session()

    def now() -> float:
        return clock[0]

    first = weather.sun_times("Москва", session=session, now_fn=now)
    assert len(session.calls) == 2

    second = weather.sun_times("  москва  ", session=session, now_fn=now)
    assert len(session.calls) == 2
    assert second == first

    fresh = weather.sun_times("Москва", session=session, now_fn=now, use_cache=False)
    assert len(session.calls) == 4
    assert fresh == first

    cached = weather.sun_times("МОСКВА", session=session, now_fn=now)
    assert len(session.calls) == 4
    assert cached == first

    clock[0] += CACHE_TTL - 1
    assert weather.sun_times("Москва", session=session, now_fn=now) == first
    assert len(session.calls) == 4
    clock[0] += 1  # ровно TTL — запись истекла
    assert weather.sun_times("Москва", session=session, now_fn=now) == first
    assert len(session.calls) == 6


def test_sun_times_other_city_has_its_own_cache_entry_and_clear_cache_resets() -> None:
    clock = [1000.0]
    moscow = sun_session("Москва")
    kazan = sun_session("Казань")
    now = lambda: clock[0]
    assert weather.sun_times("Москва", session=moscow, now_fn=now)["city"] == "Москва"
    assert weather.sun_times("Казань", session=kazan, now_fn=now)["city"] == "Казань"
    assert len(moscow.calls) == 2 and len(kazan.calls) == 2
    clear_cache()
    assert weather._SUN_CACHE == {}
    weather.sun_times("Москва", session=moscow, now_fn=now)
    assert len(moscow.calls) == 4
    assert len(kazan.calls) == 2


def test_sun_times_returns_independent_copies() -> None:
    session = sun_session()
    first = weather.sun_times("Москва", session=session)
    first["city"] = "Испорчено"
    first["daylight_seconds"] = 1
    second = weather.sun_times("Москва", session=session)
    assert len(session.calls) == 2
    assert second["city"] == "Москва"
    assert second["daylight_seconds"] == 25195


def test_sun_times_http_error_is_weather_error_and_not_cached() -> None:
    clock = [1000.0]
    session = sun_session()
    session.forecast = FakeResponse({}, status_code=500)
    with pytest.raises(WeatherError) as excinfo:
        weather.sun_times("Москва", session=session, now_fn=lambda: clock[0])
    assert "500" in str(excinfo.value) and "недоступен" in str(excinfo.value)
    assert len(session.calls) == 2

    session.forecast = FakeResponse(sun_payload())
    result = weather.sun_times("Москва", session=session, now_fn=lambda: clock[0])
    assert result["sunrise"] == "2026-12-21T08:57"
    assert len(session.calls) == 4


def test_sun_times_geocode_forecast_timeout_and_broken_json_errors() -> None:
    session = sun_session()
    session.geocode = FakeResponse({"results": []})
    with pytest.raises(WeatherError) as excinfo:
        weather.sun_times("Атлантида", session=session)
    assert "не найден" in str(excinfo.value)
    assert session.urls == [GEOCODING_URL]

    session = sun_session()
    session.forecast = requests.Timeout("secret-url")
    with pytest.raises(WeatherError) as excinfo:
        weather.sun_times("Москва", session=session)
    assert isinstance(excinfo.value.__cause__, requests.Timeout)
    assert "связ" in str(excinfo.value) and "secret-url" not in str(excinfo.value)

    session = sun_session()
    session.forecast = FakeResponse(json_exc=json.JSONDecodeError("bad", "x", 0))
    with pytest.raises(WeatherError) as excinfo:
        weather.sun_times("Москва", session=session)
    assert "некорректный ответ" in str(excinfo.value)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"daily": {}},
        {"daily": {"time": ["2026-12-21"], "sunrise": ["2026-12-21T08:57"], "sunset": [""], "daylight_duration": [25194.0]}},
        {"daily": {"time": ["2026-12-21"], "sunrise": ["2026-12-21T08:57"], "sunset": ["2026-12-21T15:57"], "daylight_duration": [None]}},
        {"daily": {"time": [], "sunrise": [], "sunset": [], "daylight_duration": []}},
    ],
)
def test_sun_times_incomplete_daily_is_weather_error(payload: dict[str, Any]) -> None:
    session = sun_session(payload=payload)
    with pytest.raises(WeatherError) as excinfo:
        weather.sun_times("Москва", session=session)
    assert "неполные данные" in str(excinfo.value)


def test_sun_answer_exact_phrase_for_moscow() -> None:
    session = sun_session()
    text = weather.sun_answer("Москва", session=session)
    assert text == (
        "В Москве сегодня восход в 08:57, закат в 15:57. Долгота дня — 7 ч 0 мин."
    )
    assert len(session.calls) == 2


def test_sun_answer_custom_city_uses_prepositional_and_payload() -> None:
    session = sun_session("Казань")
    text = weather.sun_answer("Казань", session=session)
    assert text == (
        "В Казани сегодня восход в 08:57, закат в 15:57. Долгота дня — 7 ч 0 мин."
    )


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0, "0 ч 0 мин"), (3600, "1 ч 0 мин"), (5400, "1 ч 30 мин"), (25194.63, "7 ч 0 мин")],
)
def test_sun_answer_daylight_duration_formatting(
    seconds: float, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        weather,
        "sun_times",
        lambda *args, **kwargs: {
            "city": "Москва",
            "date": "2026-12-21",
            "sunrise": "2026-12-21T08:57",
            "sunset": "2026-12-21T15:57",
            "daylight_seconds": seconds,
        },
    )
    text = weather.sun_answer("Москва")
    assert expected in text


def test_sun_answer_propagates_weather_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise WeatherError("нет связи с сервисом погоды")

    monkeypatch.setattr(weather, "sun_times", boom)
    with pytest.raises(WeatherError):
        weather.sun_answer("Москва")
