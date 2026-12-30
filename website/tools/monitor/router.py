import asyncio
import logging
from datetime import UTC, datetime, timedelta

from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from fastapi import APIRouter, Request

from . import heating_changes_collection, sensor_data_collection
from .models import (
    HeatingChange,
    HeatingSeries,
    SensorData,
    SensorDataMessage,
    SensorDataPoints,
    TimeseriesData,
    TimeseriesDataPoint,
    TimeseriesDataResponse,
    build_heating_series,
    select_heating_changes,
)

# Devices whose readings should not be shown on the monitor
IGNORED_DEVICES = frozenset({"Office Thermometer", "Bedroom Thermometer"})

# Set the base template location
TEMPLATES = Jinja2Templates("/app/templates")

# Instantiate the router object, ensure every request checks the user can use the tools
monitor_router = APIRouter(prefix="/monitor")


# Gets the Monitor Router
@monitor_router.get("/", response_class=HTMLResponse)
async def monitor(request: Request) -> HTMLResponse:
    logging.info("Monitor page requested")
    sensor_data = await get_data()
    return TEMPLATES.TemplateResponse(
        request,
        "tools/monitor/monitor.html",
        {"request": request, "sensor_data": sensor_data},
    )


# Endpoint to get the monitor data
@monitor_router.get("/latest_data", response_class=JSONResponse)
@monitor_router.get("/latest_data/", response_class=JSONResponse)
async def latest_data() -> SensorDataPoints:
    logging.info("Monitor data requested")

    # Get the latest data
    return await get_data()


async def get_data() -> SensorDataPoints:
    # Get the latest data
    if sensor_data_collection is not None:
        # Get the most recent entry for each device_name sorted by device_name
        latest_data_db = sensor_data_collection.aggregate(
            [
                {"$sort": {"device_name": 1, "timestamp": -1}},
                {
                    "$group": {
                        "_id": "$device_name",
                        "data": {"$first": "$$ROOT"},
                    }
                },
            ]
        )

        # Convert the data to a list
        latest_data = [
            SensorData.model_validate(item["data"])
            async for item in latest_data_db
            if item["data"]["device_name"] not in IGNORED_DEVICES
        ]

        # Sort the data by device_name
        latest_data.sort(key=lambda x: x.device_name)

        # Create a message for each data point
        return SensorDataPoints(
            data=[
                SensorDataMessage(
                    device_name=data.device_name,
                    timestamp=data.timestamp.astimezone(UTC),
                    online=data.online,
                    temperature=data.temperature,
                    humidity=data.humidity,
                    device_id=data.device_name.lower().replace(" ", "-"),
                )
                for data in latest_data
            ]
        )

    return SensorDataPoints(data=[])


async def _timeseries_for_device(
    device_name: str, since: datetime, *, newer_than: bool
) -> TimeseriesData:
    assert sensor_data_collection is not None
    collection = sensor_data_collection

    data = collection.find(
        {
            "device_name": device_name,
            "timestamp": {"$gt" if newer_than else "$gte": since},
        }
    ).sort([("timestamp", 1)])

    data_list = [SensorData.model_validate(item) async for item in data]

    return TimeseriesData(
        device_id=device_name.lower().replace(" ", "-"),
        data=[
            TimeseriesDataPoint(
                timestamp=item.timestamp.astimezone(UTC).isoformat(),
                temp=item.temperature,
                humidity=item.humidity,
            )
            for item in data_list
        ],
    )


async def _load_heating_series(since: datetime) -> HeatingSeries | None:
    """Load heating changes with the same 14-day `since` as the room series.

    `since` is the naive `datetime.now() - 14 days` already used for sensor_data.
    Stored timestamps are UTC. The window rows choose the thermostat. The prior
    row is that device's newest change before `since`. A steady log with one
    device and no row inside the window still returns that newest change.
    """
    if heating_changes_collection is None:
        return None

    cursor = heating_changes_collection.find({"timestamp": {"$gte": since}}).sort(
        [("timestamp", 1)]
    )
    window = [HeatingChange.model_validate(item) async for item in cursor]
    names = {row.device_name for row in window}
    if len(names) > 1:
        return None

    prior: HeatingChange | None = None
    steady_newest: HeatingChange | None = None
    steady_has_other_device = False
    if len(names) == 1:
        device_name = next(iter(names))
        prior_doc = await heating_changes_collection.find_one(
            {"device_name": device_name, "timestamp": {"$lt": since}},
            sort=[("timestamp", -1)],
        )
        if prior_doc is not None:
            prior = HeatingChange.model_validate(prior_doc)
    else:
        newest_doc = await heating_changes_collection.find_one(
            sort=[("timestamp", -1)]
        )
        if newest_doc is None:
            return None
        steady_newest = HeatingChange.model_validate(newest_doc)
        other_doc = await heating_changes_collection.find_one(
            {"device_name": {"$ne": steady_newest.device_name}}
        )
        steady_has_other_device = other_doc is not None

    selected = select_heating_changes(
        window,
        prior,
        steady_newest=steady_newest,
        steady_has_other_device=steady_has_other_device,
    )
    if selected is None:
        return None
    return build_heating_series(selected)


def _naive_utc(value: datetime) -> datetime:
    """Match heating_changes, which stores naive UTC timestamps."""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


# Endpoint to get the timeseries data.
# None fields (absent mode/setpoint, or no heating series) are omitted.
@monitor_router.get(
    "/timeseries",
    response_class=JSONResponse,
    response_model_exclude_none=True,
)
@monitor_router.get(
    "/timeseries/",
    response_class=JSONResponse,
    response_model_exclude_none=True,
)
async def timeseries(after: datetime | None = None) -> TimeseriesDataResponse:
    logging.info("Timeseries data requested")

    if sensor_data_collection is None:
        return TimeseriesDataResponse(data=[])

    # Get the device names, excluding ignored devices
    device_names: list[str] = [
        name
        for name in await sensor_data_collection.distinct("device_name")
        if name not in IGNORED_DEVICES
    ]

    logging.debug(f"Device names: {device_names}")

    # Full reads cover 14 days so daily and weekly charts, including the
    # previous period, can be filtered in the browser. `after` returns only
    # points newer than the chart already holds. Heating stays a 14-day read:
    # the series is small, and the row before the window clips the first band.
    # sensor_data / heating_changes store naive UTC timestamps, so keep the
    # window naive UTC (explicitly converted from aware UTC) for comparisons.
    window_start = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=14)
    since = window_start
    newer_than = False
    if after is not None:
        requested = _naive_utc(after)
        if requested >= window_start:
            since = requested
            newer_than = True
    timeseries_data = list(
        await asyncio.gather(
            *[
                _timeseries_for_device(name, since, newer_than=newer_than)
                for name in device_names
            ]
        )
    )
    heating = await _load_heating_series(window_start)

    # Return the timeseries data
    return TimeseriesDataResponse(data=timeseries_data, heating=heating)


# Heating-time dialog. Wider than the chart's 14 days, so it is its own read.
# `since` is the start of the earliest window on screen. The prior row is included.
@monitor_router.get(
    "/heating",
    response_class=JSONResponse,
    response_model_exclude_none=True,
)
@monitor_router.get(
    "/heating/",
    response_class=JSONResponse,
    response_model_exclude_none=True,
)
async def heating_span(since: datetime) -> HeatingSeries | None:
    logging.info("Heating span requested")
    return await _load_heating_series(_naive_utc(since))
