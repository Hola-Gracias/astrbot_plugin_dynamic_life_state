import asyncio
import math
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime

from aiohttp import ClientError, ClientResponseError, ClientSession, ClientTimeout

from .time_slot import DEFAULT_TIMEZONE
from .weather import FORECAST_SLOT_RANGES, WeatherSlot

_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_HOURLY = (
    "temperature_2m,weather_code,precipitation_probability,"
    "wind_speed_10m,wind_direction_10m"
)
# In descending order of significance within a three-hour interval.
_WMO_CODES = {
    "雷阵雨": (95, 96, 99),
    "大雪": (75, 86),
    "中雪": (73,),
    "小雪": (71, 77, 85),
    "大雨": (65, 67, 82),
    "中雨": (63, 81),
    "小雨": (51, 53, 55, 56, 57, 61, 66),
    "阵雨": (80,),
    "雾": (45, 48),
    "阴": (3,),
    "多云": (1, 2),
    "晴": (0,),
}
_DIRECTIONS = (
    "北",
    "北东北",
    "东北",
    "东东北",
    "东",
    "东东南",
    "东南",
    "南东南",
    "南",
    "南西南",
    "西南",
    "西西南",
    "西",
    "西西北",
    "西北",
    "北西北",
)
_WIND_LEVEL_KPH = (1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118)


@dataclass(frozen=True, slots=True)
class ForecastResult:
    slots: list[WeatherSlot]
    latitude: float
    longitude: float
    resolved_place: str


def valid_coordinates(latitude: object, longitude: object) -> bool:
    return (
        type(latitude) in (float, int)
        and -90 <= latitude <= 90
        and type(longitude) in (float, int)
        and -180 <= longitude <= 180
    )


async def fetch_weather_forecast(
    place: str,
    target: date,
    *,
    timezone_name: str = DEFAULT_TIMEZONE,
    latitude: float | None = None,
    longitude: float | None = None,
    resolved_place: str = "",
) -> ForecastResult:
    """Fetch a local calendar day, resolving the location only on a cache miss."""
    async with ClientSession(
        timeout=ClientTimeout(total=18), trust_env=True
    ) as session:
        if not valid_coordinates(latitude, longitude):
            latitude, longitude, resolved_place = await _geocode(session, place)
        payload = await _request(
            session,
            _FORECAST_URL,
            {
                "latitude": latitude,
                "longitude": longitude,
                "hourly": _HOURLY,
                "wind_speed_unit": "kmh",
                "timezone": timezone_name,
                "start_date": target.isoformat(),
                "end_date": target.isoformat(),
            },
        )
    return ForecastResult(
        _parse_forecast(payload, target), latitude, longitude, resolved_place
    )


async def _request(session: ClientSession, url: str, params: dict) -> dict:
    try:
        async with session.get(url, params=params) as response:
            response.raise_for_status()
            payload = await response.json(content_type=None)
    except ClientResponseError as exc:
        raise ValueError(f"Weather request failed (HTTP {exc.status})") from exc
    except (asyncio.TimeoutError, ClientError, ValueError) as exc:
        raise ValueError(f"Weather request failed ({type(exc).__name__})") from exc
    if not isinstance(payload, dict):
        raise ValueError("Invalid Open-Meteo response")
    return payload


async def _geocode(session: ClientSession, place: str) -> tuple[float, float, str]:
    queries = [place]
    if len(place) >= 3 and place.endswith(("市", "省", "县", "区", "都")):
        queries.append(place[:-1])
    for query in queries:
        payload = await _request(
            session,
            _GEOCODING_URL,
            {"name": query, "count": 5, "language": "zh", "format": "json"},
        )
        results = payload.get("results")
        if not results:
            continue
        if not isinstance(results, list) or not isinstance(results[0], dict):
            break
        area = results[0]
        lat, lon = area.get("latitude"), area.get("longitude")
        if not valid_coordinates(lat, lon):
            break
        labels = []
        for key in ("name", "admin1", "country"):
            part = area.get(key)
            if not isinstance(part, str) or not (label := part.strip()):
                continue
            # Municipalities may repeat the city as an administrative region.
            if label not in labels and label.removesuffix("市") not in labels:
                labels.append(label)
        return float(lat), float(lon), " · ".join(labels)
    raise ValueError(f"Unknown forecast location: {place}")


def _parse_forecast(payload: dict, target: date) -> list[WeatherSlot]:
    """Group local timestamps by wall time, including skipped and repeated hours."""
    hourly = payload.get("hourly") if isinstance(payload, dict) else None
    if not isinstance(hourly, dict) or not isinstance(hourly.get("time"), list):
        raise ValueError("Missing hourly forecast")
    times = hourly["time"]
    buckets = {clock: [] for clock in FORECAST_SLOT_RANGES}
    prefix = target.isoformat() + "T"
    for i, stamp in enumerate(times):
        if not isinstance(stamp, str) or not stamp.startswith(prefix):
            continue
        hour = datetime.fromisoformat(stamp).hour
        buckets[f"{hour // 3 * 3:02}:00"].append(i)
    if not all(buckets.values()):
        raise ValueError("Incomplete three-hour forecast")

    for key in (
        "temperature_2m",
        "weather_code",
        "precipitation_probability",
        "wind_speed_10m",
        "wind_direction_10m",
    ):
        values = hourly.get(key)
        if key == "wind_direction_10m" and values is None:
            hourly = {**hourly, key: [None] * len(times)}
            continue
        if not isinstance(values, list) or len(values) != len(times):
            raise ValueError(f"Invalid hourly series: {key}")
        if any(
            v is not None and (type(v) not in (int, float) or not math.isfinite(v))
            for v in values
        ):
            raise ValueError(f"Invalid hourly values: {key}")
    return [_aggregate(clock, indices, hourly) for clock, indices in buckets.items()]


def _aggregate(clock: str, indices: list[int], hourly: dict) -> WeatherSlot:
    temperatures = [
        hourly["temperature_2m"][i]
        for i in indices
        if hourly["temperature_2m"][i] is not None
    ]
    if not temperatures:
        raise ValueError(f"Missing temperature at {clock}")
    mean = sum(temperatures) / len(temperatures)
    codes = {hourly["weather_code"][i] for i in indices}
    condition = next(
        (name for name, group in _WMO_CODES.items() if codes.intersection(group)),
        "未知",
    )
    peak = max(indices, key=lambda i: hourly["wind_speed_10m"][i] or 0)
    speed = math.floor((hourly["wind_speed_10m"][peak] or 0) + 0.5)
    wind = "静风"
    if speed > 0:
        degrees = hourly["wind_direction_10m"][peak]
        direction = (
            _DIRECTIONS[int(degrees / 22.5 + 0.5) % 16] if degrees is not None else ""
        )
        wind = f"{direction}风 {bisect_right(_WIND_LEVEL_KPH, speed)}级"
    slot = WeatherSlot.from_dict(
        {
            "time": clock,
            "condition": condition,
            "temperature": math.floor(mean + 0.5)
            if mean >= 0
            else math.ceil(mean - 0.5),
            "precipitation": condition
            if "雨" in condition or "雪" in condition
            else "无",
            "precipitation_probability": max(
                hourly["precipitation_probability"][i] or 0 for i in indices
            ),
            "wind": wind,
        }
    )
    if slot is None:
        raise ValueError(f"Invalid forecast at {clock}")
    return slot
