"""
RouteX - City Bus Route Tracking & Alert System
Single-file Flask backend with AWS DynamoDB & SNS integration (Boto3 default
credential chain / EC2 IAM Instance Profile) and persistent Local Demo Mode.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import random
import re
import threading
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

try:
    import boto3
    from botocore.config import Config as BotoConfig
    from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

    BOTO3_AVAILABLE = True
except Exception:
    boto3 = None
    BotoConfig = None
    BotoCoreError = Exception
    ClientError = Exception
    NoCredentialsError = Exception
    BOTO3_AVAILABLE = False

# ---------------------------------------------------------------------------
# Configuration (non-secret environment variables only)
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
REQUESTED_MODE = os.getenv("ROUTEX_MODE", "auto").strip().lower()
AWS_REGION = os.getenv("AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "us-east-1")).strip()

DDB_ROUTES_TABLE = os.getenv("DDB_ROUTES_TABLE", "routex_routes").strip()
DDB_BUSES_TABLE = os.getenv("DDB_BUSES_TABLE", "routex_buses").strip()
DDB_ALERTS_TABLE = os.getenv("DDB_ALERTS_TABLE", "routex_alerts").strip()
DDB_SUBSCRIPTIONS_TABLE = os.getenv("DDB_SUBSCRIPTIONS_TABLE", "routex_subscriptions").strip()
DDB_NOTIFICATIONS_TABLE = os.getenv("DDB_NOTIFICATIONS_TABLE", "routex_notifications").strip()
SNS_TOPIC_ARN = os.getenv("SNS_TOPIC_ARN", "").strip()

DEMO_DATA_PATH = Path(os.getenv("DEMO_DATA_PATH", "instance/demo_data.json"))
if not DEMO_DATA_PATH.is_absolute():
    DEMO_DATA_PATH = BASE_DIR / DEMO_DATA_PATH

VALID_ROUTE_STATUSES = {"ACTIVE", "LIMITED", "SUSPENDED"}
VALID_BUS_STATUSES = {"ON_TIME", "DELAYED", "BREAKDOWN", "MAINTENANCE", "OFFLINE"}
VALID_OCCUPANCIES = {"LOW", "MODERATE", "HIGH", "FULL"}
VALID_DIRECTIONS = {"OUTBOUND", "INBOUND"}
VALID_ALERT_SEVERITIES = {"INFO", "WARNING", "DELAY", "DETOUR", "CRITICAL"}
VALID_ALERT_STATUSES = {"ACTIVE", "RESOLVED"}
VALID_CHANNELS = {"EMAIL", "SMS"}

SEVERITY_RANK = {
    "INFO": 1,
    "WARNING": 2,
    "DELAY": 3,
    "DETOUR": 3,
    "CRITICAL": 4,
}

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?[0-9\-\s()]{7,20}$")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] routex: %(message)s",
)
logger = logging.getLogger("routex")

app = Flask(__name__)
app.config["JSON_SORT_KEYS"] = False


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------
def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def short_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:6].upper()}"


def to_ddb_value(value: Any) -> Any:
    """Recursively convert floats to Decimal for DynamoDB serialization."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return Decimal(str(round(value, 6)))
    if isinstance(value, dict):
        return {k: to_ddb_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_ddb_value(v) for v in value]
    return value


def from_ddb_value(value: Any) -> Any:
    """Recursively convert DynamoDB Decimals back to int/float for JSON."""
    if isinstance(value, Decimal):
        if value % 1 == 0:
            return int(value)
        return float(value)
    if isinstance(value, dict):
        return {k: from_ddb_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_ddb_value(v) for v in value]
    return value


def parse_json_body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("Request body must be a valid JSON object.")
    return data


def sanitize_str(value: Any, field: str, max_len: int = 160, required: bool = False) -> str:
    if value is None:
        if required:
            raise ValueError(f"Field '{field}' is required.")
        return ""
    text = str(value).strip()
    if required and not text:
        raise ValueError(f"Field '{field}' cannot be empty.")
    if len(text) > max_len:
        raise ValueError(f"Field '{field}' must be at most {max_len} characters.")
    return text


def sanitize_float(
    value: Any,
    field: str,
    min_val: float | None = None,
    max_val: float | None = None,
    default: float | None = None,
) -> float:
    if value is None or value == "":
        if default is not None:
            return default
        raise ValueError(f"Field '{field}' is required.")
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"Field '{field}' must be a valid number.")
    if min_val is not None and num < min_val:
        raise ValueError(f"Field '{field}' must be >= {min_val}.")
    if max_val is not None and num > max_val:
        raise ValueError(f"Field '{field}' must be <= {max_val}.")
    return round(num, 4)


def sanitize_int(
    value: Any,
    field: str,
    min_val: int | None = None,
    max_val: int | None = None,
    default: int | None = None,
) -> int:
    if value is None or value == "":
        if default is not None:
            return default
        raise ValueError(f"Field '{field}' is required.")
    try:
        num = int(float(value))
    except (TypeError, ValueError):
        raise ValueError(f"Field '{field}' must be an integer.")
    if min_val is not None and num < min_val:
        raise ValueError(f"Field '{field}' must be >= {min_val}.")
    if max_val is not None and num > max_val:
        raise ValueError(f"Field '{field}' must be <= {max_val}.")
    return num


def error_response(message: str, status: int = 400, details: str | None = None):
    payload: dict[str, Any] = {"ok": False, "error": message}
    if details:
        payload["details"] = details
    return jsonify(payload), status


class ServiceUnavailableError(RuntimeError):
    """Raised when strict AWS mode cannot reach DynamoDB/SNS or lacks IAM permissions."""


# ---------------------------------------------------------------------------
# Seed data for Local Demo Mode (automatically recreates if missing)
# ---------------------------------------------------------------------------
def build_default_seed_data() -> dict[str, Any]:
    now = utc_now_iso()
    return {
        "meta": {"version": "1.0.0", "seeded_at": now, "city_name": "Metro City"},
        "routes": [
            {
                "route_id": "RT-101",
                "code": "101",
                "name": "Downtown Express",
                "origin": "Westside Station",
                "destination": "Harbor Tech Park",
                "color": "#0284c7",
                "frequency_mins": 8,
                "status": "ACTIVE",
                "operating_hours": "05:30 - 23:30",
                "fare": 2.5,
                "distance_km": 16.4,
                "stops": [
                    {"stop_id": "STP-WST", "name": "Westside Station", "x": 135, "y": 330, "lat": 12.969, "lng": 77.56, "offset_mins": 0, "landmark": "West Rail Interchange"},
                    {"stop_id": "STP-MRK", "name": "Central Market", "x": 295, "y": 345, "lat": 12.9672, "lng": 77.5775, "offset_mins": 7, "landmark": "Municipal Arcade"},
                    {"stop_id": "STP-HUB", "name": "Union Transit Hub", "x": 460, "y": 310, "lat": 12.9716, "lng": 77.5946, "offset_mins": 14, "landmark": "Central Metro Plaza"},
                    {"stop_id": "STP-CIV", "name": "Civic Center", "x": 585, "y": 295, "lat": 12.9735, "lng": 77.6062, "offset_mins": 21, "landmark": "City Hall & Library"},
                    {"stop_id": "STP-LKT", "name": "Lakeview Terrace", "x": 695, "y": 420, "lat": 12.9562, "lng": 77.619, "offset_mins": 29, "landmark": "Silver River Promenade"},
                    {"stop_id": "STP-HTP", "name": "Harbor Tech Park", "x": 790, "y": 445, "lat": 12.9522, "lng": 77.6285, "offset_mins": 36, "landmark": "Innovation Tower A"},
                ],
                "created_at": now,
                "updated_at": now,
            },
            {
                "route_id": "RT-204",
                "code": "204",
                "name": "University Loop",
                "origin": "Union Transit Hub",
                "destination": "Northgate Hospital",
                "color": "#059669",
                "frequency_mins": 10,
                "status": "ACTIVE",
                "operating_hours": "06:00 - 22:30",
                "fare": 2.0,
                "distance_km": 11.8,
                "stops": [
                    {"stop_id": "STP-HUB", "name": "Union Transit Hub", "x": 460, "y": 310, "lat": 12.9716, "lng": 77.5946, "offset_mins": 0, "landmark": "Central Metro Plaza"},
                    {"stop_id": "STP-ART", "name": "Arts Quarter", "x": 470, "y": 235, "lat": 12.9809, "lng": 77.5955, "offset_mins": 6, "landmark": "Gallery Walk"},
                    {"stop_id": "STP-UNI", "name": "Metro University", "x": 510, "y": 175, "lat": 12.9891, "lng": 77.599, "offset_mins": 13, "landmark": "Main Academic Gate"},
                    {"stop_id": "STP-BOT", "name": "Botanical Gardens", "x": 465, "y": 112, "lat": 12.9985, "lng": 77.595, "offset_mins": 19, "landmark": "Conservatory Entrance"},
                    {"stop_id": "STP-NGH", "name": "Northgate Hospital", "x": 390, "y": 95, "lat": 13.0012, "lng": 77.588, "offset_mins": 26, "landmark": "Emergency Pavilion"},
                ],
                "created_at": now,
                "updated_at": now,
            },
            {
                "route_id": "RT-307",
                "code": "307",
                "name": "Airport Rapid",
                "origin": "South Terminal",
                "destination": "SkyPort Airport",
                "color": "#d97706",
                "frequency_mins": 12,
                "status": "LIMITED",
                "operating_hours": "04:30 - 00:30",
                "fare": 5.0,
                "distance_km": 24.5,
                "stops": [
                    {"stop_id": "STP-STH", "name": "South Terminal", "x": 450, "y": 505, "lat": 12.9435, "lng": 77.593, "offset_mins": 0, "landmark": "Intercity Coach Bay"},
                    {"stop_id": "STP-HUB", "name": "Union Transit Hub", "x": 460, "y": 310, "lat": 12.9716, "lng": 77.5946, "offset_mins": 11, "landmark": "Central Metro Plaza"},
                    {"stop_id": "STP-MID", "name": "Midtown Plaza", "x": 640, "y": 225, "lat": 12.981, "lng": 77.613, "offset_mins": 20, "landmark": "Business District North"},
                    {"stop_id": "STP-RVB", "name": "Riverfront Bridge", "x": 715, "y": 365, "lat": 12.963, "lng": 77.621, "offset_mins": 30, "landmark": "East Pier Crossing"},
                    {"stop_id": "STP-EWM", "name": "Eastwood Mall", "x": 805, "y": 195, "lat": 12.9845, "lng": 77.6305, "offset_mins": 40, "landmark": "Grand Atrium Stop"},
                    {"stop_id": "STP-AIR", "name": "SkyPort Airport", "x": 910, "y": 105, "lat": 12.9998, "lng": 77.649, "offset_mins": 54, "landmark": "Terminal 1 Departures"},
                ],
                "created_at": now,
                "updated_at": now,
            },
            {
                "route_id": "RT-412",
                "code": "412",
                "name": "Crosstown Connector",
                "origin": "Old Town Square",
                "destination": "Eastwood Mall",
                "color": "#7c3aed",
                "frequency_mins": 15,
                "status": "ACTIVE",
                "operating_hours": "06:00 - 22:00",
                "fare": 2.75,
                "distance_km": 14.9,
                "stops": [
                    {"stop_id": "STP-OLD", "name": "Old Town Square", "x": 260, "y": 240, "lat": 12.9802, "lng": 77.5735, "offset_mins": 0, "landmark": "Heritage Clocktower"},
                    {"stop_id": "STP-WGM", "name": "Westgate Market", "x": 385, "y": 205, "lat": 12.9848, "lng": 77.5865, "offset_mins": 8, "landmark": "Farmers Pavilion"},
                    {"stop_id": "STP-UNI", "name": "Metro University", "x": 510, "y": 175, "lat": 12.9891, "lng": 77.599, "offset_mins": 15, "landmark": "Main Academic Gate"},
                    {"stop_id": "STP-MID", "name": "Midtown Plaza", "x": 640, "y": 225, "lat": 12.981, "lng": 77.613, "offset_mins": 23, "landmark": "Business District North"},
                    {"stop_id": "STP-EWM", "name": "Eastwood Mall", "x": 805, "y": 195, "lat": 12.9845, "lng": 77.6305, "offset_mins": 32, "landmark": "Grand Atrium Stop"},
                ],
                "created_at": now,
                "updated_at": now,
            },
            {
                "route_id": "RT-515",
                "code": "515",
                "name": "Harbor Shuttle",
                "origin": "Ferry Dock",
                "destination": "South Terminal",
                "color": "#e11d48",
                "frequency_mins": 10,
                "status": "ACTIVE",
                "operating_hours": "06:15 - 23:00",
                "fare": 2.25,
                "distance_km": 12.3,
                "stops": [
                    {"stop_id": "STP-FRY", "name": "Ferry Dock", "x": 895, "y": 505, "lat": 12.942, "lng": 77.643, "offset_mins": 0, "landmark": "Waterfront Jetty 3"},
                    {"stop_id": "STP-HTP", "name": "Harbor Tech Park", "x": 790, "y": 445, "lat": 12.9522, "lng": 77.6285, "offset_mins": 8, "landmark": "Innovation Tower A"},
                    {"stop_id": "STP-RVB", "name": "Riverfront Bridge", "x": 715, "y": 365, "lat": 12.963, "lng": 77.621, "offset_mins": 15, "landmark": "East Pier Crossing"},
                    {"stop_id": "STP-BYV", "name": "Bayview Apartments", "x": 600, "y": 485, "lat": 12.9462, "lng": 77.608, "offset_mins": 24, "landmark": "South Commons Park"},
                    {"stop_id": "STP-STH", "name": "South Terminal", "x": 450, "y": 505, "lat": 12.9435, "lng": 77.593, "offset_mins": 32, "landmark": "Intercity Coach Bay"},
                ],
                "created_at": now,
                "updated_at": now,
            },
            {
                "route_id": "RT-620",
                "code": "620",
                "name": "Medical & Campus Line",
                "origin": "Northgate Hospital",
                "destination": "Greenfield Depot",
                "color": "#0d9488",
                "frequency_mins": 14,
                "status": "ACTIVE",
                "operating_hours": "05:45 - 22:45",
                "fare": 2.5,
                "distance_km": 15.6,
                "stops": [
                    {"stop_id": "STP-NGH", "name": "Northgate Hospital", "x": 390, "y": 95, "lat": 13.0012, "lng": 77.588, "offset_mins": 0, "landmark": "Emergency Pavilion"},
                    {"stop_id": "STP-SCI", "name": "Science Park", "x": 270, "y": 140, "lat": 12.9942, "lng": 77.5742, "offset_mins": 9, "landmark": "BioLab Complex"},
                    {"stop_id": "STP-OLD", "name": "Old Town Square", "x": 260, "y": 240, "lat": 12.9802, "lng": 77.5735, "offset_mins": 17, "landmark": "Heritage Clocktower"},
                    {"stop_id": "STP-WST", "name": "Westside Station", "x": 135, "y": 330, "lat": 12.969, "lng": 77.56, "offset_mins": 26, "landmark": "West Rail Interchange"},
                    {"stop_id": "STP-GRN", "name": "Greenfield Depot", "x": 240, "y": 465, "lat": 12.9495, "lng": 77.5715, "offset_mins": 34, "landmark": "Civic Bus Garage"},
                ],
                "created_at": now,
                "updated_at": now,
            },
        ],
        "buses": [
            {"bus_id": "BUS-101A", "fleet_number": "RX-101", "plate_number": "MC-01-BX-1101", "route_id": "RT-101", "driver_name": "Arjun Mehta", "status": "ON_TIME", "current_stop_index": 1, "direction": "OUTBOUND", "progress": 0.45, "x": 369.3, "y": 329.3, "lat": 12.9692, "lng": 77.5852, "speed_kmh": 34, "occupancy": "MODERATE", "delay_mins": 0, "capacity": 52, "fuel_or_battery_pct": 82, "last_updated": now},
            {"bus_id": "BUS-101B", "fleet_number": "RX-102", "plate_number": "MC-01-BX-1102", "route_id": "RT-101", "driver_name": "Priya Nair", "status": "ON_TIME", "current_stop_index": 4, "direction": "INBOUND", "progress": 0.3, "x": 662.0, "y": 382.5, "lat": 12.9614, "lng": 77.6152, "speed_kmh": 31, "occupancy": "HIGH", "delay_mins": 1, "capacity": 52, "fuel_or_battery_pct": 68, "last_updated": now},
            {"bus_id": "BUS-204A", "fleet_number": "RX-204", "plate_number": "MC-02-BX-2204", "route_id": "RT-204", "driver_name": "Daniel Brooks", "status": "ON_TIME", "current_stop_index": 1, "direction": "OUTBOUND", "progress": 0.6, "x": 494.0, "y": 199.0, "lat": 12.9858, "lng": 77.5976, "speed_kmh": 28, "occupancy": "HIGH", "delay_mins": 0, "capacity": 48, "fuel_or_battery_pct": 74, "last_updated": now},
            {"bus_id": "BUS-307A", "fleet_number": "RX-307", "plate_number": "MC-03-BX-3307", "route_id": "RT-307", "driver_name": "Carlos Alvarez", "status": "DELAYED", "current_stop_index": 2, "direction": "OUTBOUND", "progress": 0.55, "x": 681.3, "y": 302.0, "lat": 12.9711, "lng": 77.6174, "speed_kmh": 14, "occupancy": "FULL", "delay_mins": 14, "capacity": 60, "fuel_or_battery_pct": 63, "last_updated": now},
            {"bus_id": "BUS-412A", "fleet_number": "RX-412", "plate_number": "MC-04-BX-4412", "route_id": "RT-412", "driver_name": "Rohan Verma", "status": "DELAYED", "current_stop_index": 1, "direction": "OUTBOUND", "progress": 0.35, "x": 428.8, "y": 194.5, "lat": 12.9863, "lng": 77.5909, "speed_kmh": 16, "occupancy": "MODERATE", "delay_mins": 11, "capacity": 45, "fuel_or_battery_pct": 54, "last_updated": now},
            {"bus_id": "BUS-515A", "fleet_number": "RX-515", "plate_number": "MC-05-BX-5515", "route_id": "RT-515", "driver_name": "Vikram Singh", "status": "ON_TIME", "current_stop_index": 0, "direction": "OUTBOUND", "progress": 0.65, "x": 826.8, "y": 466.0, "lat": 12.9486, "lng": 77.6336, "speed_kmh": 32, "occupancy": "MODERATE", "delay_mins": 0, "capacity": 40, "fuel_or_battery_pct": 76, "last_updated": now},
            {"bus_id": "BUS-620A", "fleet_number": "RX-620", "plate_number": "MC-06-BX-6620", "route_id": "RT-620", "driver_name": "David Chen", "status": "ON_TIME", "current_stop_index": 2, "direction": "OUTBOUND", "progress": 0.5, "x": 197.5, "y": 285.0, "lat": 12.9746, "lng": 77.5668, "speed_kmh": 30, "occupancy": "MODERATE", "delay_mins": 0, "capacity": 48, "fuel_or_battery_pct": 85, "last_updated": now},
        ],
        "alerts": [
            {
                "alert_id": "ALT-9001",
                "route_id": "RT-307",
                "severity": "DELAY",
                "title": "Signal Congestion near Riverfront Bridge",
                "message": "Airport Rapid buses heading toward SkyPort Airport are experiencing 12-15 min delays due to signal maintenance.",
                "affected_stops": ["Midtown Plaza", "Riverfront Bridge", "Eastwood Mall"],
                "status": "ACTIVE",
                "eta_impact_mins": 14,
                "reported_by": "Central Traffic Control",
                "created_at": now,
                "updated_at": now,
                "resolved_at": None,
            }
        ],
        "subscriptions": [
            {
                "subscription_id": "SUB-1001",
                "route_id": "RT-307",
                "subscriber_name": "Ananya Sharma",
                "contact": "ananya.sharma@metro.example",
                "channel": "EMAIL",
                "min_severity": "DELAY",
                "active": True,
                "created_at": now,
            }
        ],
        "notifications": [],
    }


# ---------------------------------------------------------------------------
# Coordinate interpolation & ETA calculation helpers
# ---------------------------------------------------------------------------
def interpolate_bus_position(bus: dict[str, Any], route: dict[str, Any]) -> dict[str, Any]:
    """Compute exact (x, y, lat, lng) for a bus from its stop index, direction, and progress."""
    stops = route.get("stops") or []
    if not stops:
        return bus
    if len(stops) == 1:
        s = stops[0]
        bus["current_stop_index"] = 0
        bus["progress"] = 0.0
        bus["x"] = round(float(s["x"]), 1)
        bus["y"] = round(float(s["y"]), 1)
        bus["lat"] = round(float(s["lat"]), 4)
        bus["lng"] = round(float(s["lng"]), 4)
        return bus

    idx = max(0, min(int(bus.get("current_stop_index", 0)), len(stops) - 1))
    direction = bus.get("direction", "OUTBOUND")
    if direction not in VALID_DIRECTIONS:
        direction = "OUTBOUND"
    progress = max(0.0, min(1.0, float(bus.get("progress", 0.0))))

    if direction == "OUTBOUND":
        nxt_idx = min(idx + 1, len(stops) - 1)
    else:
        nxt_idx = max(idx - 1, 0)

    a = stops[idx]
    b = stops[nxt_idx]
    bus["current_stop_index"] = idx
    bus["direction"] = direction
    bus["progress"] = round(progress, 3)
    bus["x"] = round(float(a["x"]) + (float(b["x"]) - float(a["x"])) * progress, 1)
    bus["y"] = round(float(a["y"]) + (float(b["y"]) - float(a["y"])) * progress, 1)
    bus["lat"] = round(float(a["lat"]) + (float(b["lat"]) - float(a["lat"])) * progress, 4)
    bus["lng"] = round(float(a["lng"]) + (float(b["lng"]) - float(a["lng"])) * progress, 4)
    return bus


def enrich_bus(bus: dict[str, Any], routes_by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    item = copy.deepcopy(bus)
    route = routes_by_id.get(item.get("route_id", ""))
    if route:
        stops = route.get("stops") or []
        item["route_code"] = route.get("code", "")
        item["route_name"] = route.get("name", "")
        item["route_color"] = route.get("color", "#0284c7")
        if stops:
            idx = max(0, min(int(item.get("current_stop_index", 0)), len(stops) - 1))
            direction = item.get("direction", "OUTBOUND")
            nxt_idx = min(idx + 1, len(stops) - 1) if direction == "OUTBOUND" else max(idx - 1, 0)
            item["current_stop_name"] = stops[idx]["name"]
            item["next_stop_name"] = stops[nxt_idx]["name"]
            if nxt_idx == idx:
                item["next_stop_eta_mins"] = 0 if item.get("status") in {"ON_TIME", "DELAYED"} else None
            else:
                seg_mins = abs(float(stops[nxt_idx].get("offset_mins", 7)) - float(stops[idx].get("offset_mins", 0)))
                seg_mins = max(seg_mins, 4.0)
                base_eta = seg_mins * (1.0 - float(item.get("progress", 0.0)))
                item["next_stop_eta_mins"] = max(1, round(base_eta + float(item.get("delay_mins", 0)) * 0.25))
        else:
            item["current_stop_name"] = "Unknown"
            item["next_stop_name"] = "Unknown"
            item["next_stop_eta_mins"] = None
    else:
        item["route_code"] = "—"
        item["route_name"] = "Unassigned"
        item["route_color"] = "#64748b"
        item["current_stop_name"] = "Depot"
        item["next_stop_name"] = "—"
        item["next_stop_eta_mins"] = None
    return item


def compute_route_etas(route: dict[str, Any], route_buses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Estimate live arrival minutes for each stop on a route based on active buses."""
    stops = route.get("stops") or []
    freq = max(4, int(route.get("frequency_mins", 10)))
    active_buses = [b for b in route_buses if b.get("status") in {"ON_TIME", "DELAYED"}]
    result = []

    for i, stop in enumerate(stops):
        stop_offset = float(stop.get("offset_mins", i * 7))
        best_eta: float | None = None
        approaching_bus = None
        status_label = "SCHEDULED"

        for bus in active_buses:
            b_idx = max(0, min(int(bus.get("current_stop_index", 0)), len(stops) - 1))
            b_dir = bus.get("direction", "OUTBOUND")
            b_prog = float(bus.get("progress", 0.0))
            delay = float(bus.get("delay_mins", 0))

            if b_dir == "OUTBOUND":
                nxt_idx = min(b_idx + 1, len(stops) - 1)
                pos_offset = float(stops[b_idx].get("offset_mins", 0)) + b_prog * (
                    float(stops[nxt_idx].get("offset_mins", 0)) - float(stops[b_idx].get("offset_mins", 0))
                )
                if pos_offset <= stop_offset + 0.3:
                    eta = max(0.0, stop_offset - pos_offset) + delay * 0.6
                else:
                    total_trip = max(10.0, float(stops[-1].get("offset_mins", 30)))
                    eta = (total_trip - pos_offset) + (total_trip - stop_offset) + delay * 0.4
            else:
                nxt_idx = max(b_idx - 1, 0)
                pos_offset = float(stops[b_idx].get("offset_mins", 0)) - b_prog * (
                    float(stops[b_idx].get("offset_mins", 0)) - float(stops[nxt_idx].get("offset_mins", 0))
                )
                if pos_offset >= stop_offset - 0.3:
                    eta = max(0.0, pos_offset - stop_offset) + delay * 0.6
                else:
                    eta = pos_offset + stop_offset + delay * 0.4

            if best_eta is None or eta < best_eta:
                best_eta = eta
                approaching_bus = bus.get("fleet_number")
                status_label = "DELAYED" if bus.get("status") == "DELAYED" or delay >= 6 else "ON_TIME"

        if best_eta is None:
            best_eta = (i % 3) * 4 + freq
            status_label = "LIMITED" if route.get("status") != "ACTIVE" else "SCHEDULED"

        eta_mins = max(1, round(best_eta))
        result.append(
            {
                **stop,
                "stop_order": i + 1,
                "eta_mins": eta_mins,
                "approaching_bus": approaching_bus,
                "eta_status": status_label,
            }
        )
    return result


# ---------------------------------------------------------------------------
# Data Store (AWS DynamoDB vs Persistent Local JSON Demo Store)
# ---------------------------------------------------------------------------
class RouteXStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.mode = "demo"
        self.mode_reason = "Local demo mode active."
        self.aws_configured = False
        self.aws_tables_ready = False
        self.ddb_resource = None
        self.sns_client = None
        self.tables: dict[str, Any] = {}
        self.last_error: str | None = None
        self._init_backend()

    def _init_backend(self) -> None:
        """Select AWS or Local Demo mode without ever using hardcoded credentials."""
        if REQUESTED_MODE == "demo":
            self.mode = "demo"
            self.mode_reason = "ROUTEX_MODE=demo — using persistent local JSON storage."
            self._ensure_demo_file()
            return

        if not BOTO3_AVAILABLE:
            if REQUESTED_MODE == "aws":
                self.mode = "aws"
                self.mode_reason = "Boto3 is not installed. Cannot run in strict AWS mode."
                self.last_error = "Missing boto3 package."
            else:
                self.mode = "demo"
                self.mode_reason = "Boto3 unavailable — falling back to Local Demo Mode."
                self._ensure_demo_file()
            return

        boto_cfg = BotoConfig(
            region_name=AWS_REGION,
            connect_timeout=2,
            read_timeout=3,
            retries={"max_attempts": 1},
        )
        try:
            session = boto3.Session(region_name=AWS_REGION)
            creds = session.get_credentials()
            if creds is None:
                if REQUESTED_MODE == "aws":
                    self.mode = "aws"
                    self.aws_configured = False
                    self.mode_reason = (
                        "ROUTEX_MODE=aws, but no IAM credentials or EC2 instance profile "
                        "were found via Boto3's default credential chain."
                    )
                    self.last_error = self.mode_reason
                else:
                    self.mode = "demo"
                    self.mode_reason = (
                        "No AWS IAM credentials or EC2 instance profile detected — "
                        "running in Local Demo Mode with persistent storage."
                    )
                    self._ensure_demo_file()
                return

            self.aws_configured = True
            ddb = session.resource("dynamodb", config=boto_cfg)
            sns = session.client("sns", config=boto_cfg)

            table_names = {
                "routes": DDB_ROUTES_TABLE,
                "buses": DDB_BUSES_TABLE,
                "alerts": DDB_ALERTS_TABLE,
                "subscriptions": DDB_SUBSCRIPTIONS_TABLE,
                "notifications": DDB_NOTIFICATIONS_TABLE,
            }
            # Lightweight connectivity check on routes table
            routes_table = ddb.Table(DDB_ROUTES_TABLE)
            routes_table.load()

            self.ddb_resource = ddb
            self.sns_client = sns
            self.tables = {k: ddb.Table(name) for k, name in table_names.items()}
            self.aws_tables_ready = True
            self.mode = "aws"
            self.mode_reason = f"Connected to Amazon DynamoDB & SNS in {AWS_REGION}."
            logger.info(self.mode_reason)
        except Exception as exc:
            msg = str(exc)
            logger.warning("AWS initialization check failed: %s", msg)
            if REQUESTED_MODE == "aws":
                self.mode = "aws"
                self.aws_tables_ready = False
                self.mode_reason = (
                    "ROUTEX_MODE=aws, but DynamoDB could not be reached. "
                    "Verify IAM instance profile permissions and table names."
                )
                self.last_error = msg
            else:
                self.mode = "demo"
                self.aws_tables_ready = False
                self.mode_reason = (
                    "AWS DynamoDB unreachable — running in Local Demo Mode "
                    "(instance/demo_data.json)."
                )
                self.last_error = msg
                self._ensure_demo_file()

    @property
    def is_aws(self) -> bool:
        return self.mode == "aws"

    def _require_aws_ready(self) -> None:
        if not self.aws_tables_ready or not self.tables:
            raise ServiceUnavailableError(
                self.mode_reason or "AWS DynamoDB backend is not ready. Check IAM role and table config."
            )

    # ---- Local JSON persistence helpers ----
    def _ensure_demo_file(self) -> None:
        with self._lock:
            DEMO_DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
            if not DEMO_DATA_PATH.exists():
                self._write_demo_unlocked(build_default_seed_data())
                logger.info("Seeded local demo data at %s", DEMO_DATA_PATH)
            else:
                try:
                    with DEMO_DATA_PATH.open("r", encoding="utf-8") as fh:
                        data = json.load(fh)
                    for key in ("routes", "buses", "alerts", "subscriptions", "notifications"):
                        if key not in data or not isinstance(data[key], list):
                            raise ValueError(f"Missing collection: {key}")
                except Exception as exc:
                    logger.warning("Invalid demo_data.json (%s); recreating seed file.", exc)
                    self._write_demo_unlocked(build_default_seed_data())

    def _read_demo_unlocked(self) -> dict[str, Any]:
        self._ensure_demo_file()
        with DEMO_DATA_PATH.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def _write_demo_unlocked(self, data: dict[str, Any]) -> None:
        DEMO_DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = DEMO_DATA_PATH.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_path, DEMO_DATA_PATH)

    def reset_demo_data(self) -> dict[str, Any]:
        if self.is_aws:
            raise ValueError("Demo reset is only available in Local Demo Mode.")
        with self._lock:
            seed = build_default_seed_data()
            self._write_demo_unlocked(seed)
            return seed

    # ---- DynamoDB scan helper ----
    def _ddb_scan_all(self, table_key: str) -> list[dict[str, Any]]:
        self._require_aws_ready()
        table = self.tables[table_key]
        try:
            items: list[dict[str, Any]] = []
            resp = table.scan()
            items.extend(resp.get("Items", []))
            while "LastEvaluatedKey" in resp:
                resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
                items.extend(resp.get("Items", []))
            return [from_ddb_value(i) for i in items]
        except (ClientError, NoCredentialsError, BotoCoreError) as exc:
            logger.error("DynamoDB scan failed for %s: %s", table_key, exc)
            raise ServiceUnavailableError(f"DynamoDB scan failed for '{table_key}': {exc}") from exc

    # ---- Routes CRUD ----
    def list_routes(self) -> list[dict[str, Any]]:
        if self.is_aws:
            items = self._ddb_scan_all("routes")
        else:
            with self._lock:
                items = copy.deepcopy(self._read_demo_unlocked()["routes"])
        return sorted(items, key=lambda r: str(r.get("code", "")))

    def get_route(self, route_id: str) -> dict[str, Any] | None:
        if self.is_aws:
            self._require_aws_ready()
            try:
                resp = self.tables["routes"].get_item(Key={"route_id": route_id})
                item = resp.get("Item")
                return from_ddb_value(item) if item else None
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB get_route failed: {exc}") from exc
        with self._lock:
            for r in self._read_demo_unlocked()["routes"]:
                if r["route_id"] == route_id:
                    return copy.deepcopy(r)
            return None

    def put_route(self, route: dict[str, Any]) -> dict[str, Any]:
        if self.is_aws:
            self._require_aws_ready()
            try:
                self.tables["routes"].put_item(Item=to_ddb_value(route))
                return route
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB put_route failed: {exc}") from exc
        with self._lock:
            data = self._read_demo_unlocked()
            routes = data["routes"]
            for i, existing in enumerate(routes):
                if existing["route_id"] == route["route_id"]:
                    routes[i] = route
                    break
            else:
                routes.append(route)
            self._write_demo_unlocked(data)
            return copy.deepcopy(route)

    def delete_route(self, route_id: str) -> bool:
        if self.is_aws:
            self._require_aws_ready()
            try:
                resp = self.tables["routes"].delete_item(
                    Key={"route_id": route_id}, ReturnValues="ALL_OLD"
                )
                return "Attributes" in resp
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB delete_route failed: {exc}") from exc
        with self._lock:
            data = self._read_demo_unlocked()
            before = len(data["routes"])
            data["routes"] = [r for r in data["routes"] if r["route_id"] != route_id]
            if len(data["routes"]) == before:
                return False
            self._write_demo_unlocked(data)
            return True

    # ---- Buses CRUD ----
    def list_buses(self) -> list[dict[str, Any]]:
        if self.is_aws:
            items = self._ddb_scan_all("buses")
        else:
            with self._lock:
                items = copy.deepcopy(self._read_demo_unlocked()["buses"])
        return sorted(items, key=lambda b: str(b.get("fleet_number", b.get("bus_id", ""))))

    def get_bus(self, bus_id: str) -> dict[str, Any] | None:
        if self.is_aws:
            self._require_aws_ready()
            try:
                resp = self.tables["buses"].get_item(Key={"bus_id": bus_id})
                item = resp.get("Item")
                return from_ddb_value(item) if item else None
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB get_bus failed: {exc}") from exc
        with self._lock:
            for b in self._read_demo_unlocked()["buses"]:
                if b["bus_id"] == bus_id:
                    return copy.deepcopy(b)
            return None

    def put_bus(self, bus: dict[str, Any]) -> dict[str, Any]:
        if self.is_aws:
            self._require_aws_ready()
            try:
                self.tables["buses"].put_item(Item=to_ddb_value(bus))
                return bus
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB put_bus failed: {exc}") from exc
        with self._lock:
            data = self._read_demo_unlocked()
            buses = data["buses"]
            for i, existing in enumerate(buses):
                if existing["bus_id"] == bus["bus_id"]:
                    buses[i] = bus
                    break
            else:
                buses.append(bus)
            self._write_demo_unlocked(data)
            return copy.deepcopy(bus)

    def put_buses_batch(self, buses: list[dict[str, Any]]) -> None:
        if self.is_aws:
            self._require_aws_ready()
            try:
                with self.tables["buses"].batch_writer() as batch:
                    for b in buses:
                        batch.put_item(Item=to_ddb_value(b))
                return
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB batch update failed: {exc}") from exc
        with self._lock:
            data = self._read_demo_unlocked()
            by_id = {b["bus_id"]: b for b in data["buses"]}
            for b in buses:
                by_id[b["bus_id"]] = b
            data["buses"] = list(by_id.values())
            self._write_demo_unlocked(data)

    def delete_bus(self, bus_id: str) -> bool:
        if self.is_aws:
            self._require_aws_ready()
            try:
                resp = self.tables["buses"].delete_item(
                    Key={"bus_id": bus_id}, ReturnValues="ALL_OLD"
                )
                return "Attributes" in resp
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB delete_bus failed: {exc}") from exc
        with self._lock:
            data = self._read_demo_unlocked()
            before = len(data["buses"])
            data["buses"] = [b for b in data["buses"] if b["bus_id"] != bus_id]
            if len(data["buses"]) == before:
                return False
            self._write_demo_unlocked(data)
            return True

    # ---- Alerts CRUD (PK: alert_id, SK: created_at in DynamoDB) ----
    def list_alerts(self) -> list[dict[str, Any]]:
        if self.is_aws:
            items = self._ddb_scan_all("alerts")
        else:
            with self._lock:
                items = copy.deepcopy(self._read_demo_unlocked()["alerts"])
        return sorted(items, key=lambda a: str(a.get("created_at", "")), reverse=True)

    def get_alert(self, alert_id: str) -> dict[str, Any] | None:
        if self.is_aws:
            items = self._ddb_scan_all("alerts")
            for a in items:
                if a.get("alert_id") == alert_id:
                    return a
            return None
        with self._lock:
            for a in self._read_demo_unlocked()["alerts"]:
                if a["alert_id"] == alert_id:
                    return copy.deepcopy(a)
            return None

    def put_alert(self, alert: dict[str, Any]) -> dict[str, Any]:
        if self.is_aws:
            self._require_aws_ready()
            try:
                self.tables["alerts"].put_item(Item=to_ddb_value(alert))
                return alert
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB put_alert failed: {exc}") from exc
        with self._lock:
            data = self._read_demo_unlocked()
            alerts = data["alerts"]
            for i, existing in enumerate(alerts):
                if existing["alert_id"] == alert["alert_id"]:
                    alerts[i] = alert
                    break
            else:
                alerts.append(alert)
            self._write_demo_unlocked(data)
            return copy.deepcopy(alert)

    def delete_alert(self, alert_id: str) -> bool:
        existing = self.get_alert(alert_id)
        if not existing:
            return False
        if self.is_aws:
            self._require_aws_ready()
            try:
                self.tables["alerts"].delete_item(
                    Key={
                        "alert_id": existing["alert_id"],
                        "created_at": existing["created_at"],
                    }
                )
                return True
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB delete_alert failed: {exc}") from exc
        with self._lock:
            data = self._read_demo_unlocked()
            before = len(data["alerts"])
            data["alerts"] = [a for a in data["alerts"] if a["alert_id"] != alert_id]
            if len(data["alerts"]) == before:
                return False
            self._write_demo_unlocked(data)
            return True

    # ---- Subscriptions CRUD (PK: route_id, SK: subscription_id in DynamoDB) ----
    def list_subscriptions(self) -> list[dict[str, Any]]:
        if self.is_aws:
            items = self._ddb_scan_all("subscriptions")
        else:
            with self._lock:
                items = copy.deepcopy(self._read_demo_unlocked()["subscriptions"])
        return sorted(items, key=lambda s: str(s.get("created_at", "")), reverse=True)

    def get_subscription(self, subscription_id: str) -> dict[str, Any] | None:
        for s in self.list_subscriptions():
            if s.get("subscription_id") == subscription_id:
                return s
        return None

    def put_subscription(self, sub: dict[str, Any]) -> dict[str, Any]:
        if self.is_aws:
            self._require_aws_ready()
            try:
                self.tables["subscriptions"].put_item(Item=to_ddb_value(sub))
                return sub
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB put_subscription failed: {exc}") from exc
        with self._lock:
            data = self._read_demo_unlocked()
            subs = data["subscriptions"]
            for i, existing in enumerate(subs):
                if existing["subscription_id"] == sub["subscription_id"]:
                    subs[i] = sub
                    break
            else:
                subs.append(sub)
            self._write_demo_unlocked(data)
            return copy.deepcopy(sub)

    def delete_subscription(self, subscription_id: str) -> bool:
        existing = self.get_subscription(subscription_id)
        if not existing:
            return False
        if self.is_aws:
            self._require_aws_ready()
            try:
                self.tables["subscriptions"].delete_item(
                    Key={
                        "route_id": existing["route_id"],
                        "subscription_id": existing["subscription_id"],
                    }
                )
                return True
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB delete_subscription failed: {exc}") from exc
        with self._lock:
            data = self._read_demo_unlocked()
            before = len(data["subscriptions"])
            data["subscriptions"] = [
                s for s in data["subscriptions"] if s["subscription_id"] != subscription_id
            ]
            if len(data["subscriptions"]) == before:
                return False
            self._write_demo_unlocked(data)
            return True

    # ---- Notifications Audit Log (PK: notification_id, SK: sent_at) ----
    def list_notifications(self, limit: int = 100) -> list[dict[str, Any]]:
        if self.is_aws:
            items = self._ddb_scan_all("notifications")
        else:
            with self._lock:
                items = copy.deepcopy(self._read_demo_unlocked()["notifications"])
        items.sort(key=lambda n: str(n.get("sent_at", "")), reverse=True)
        return items[:limit]

    def put_notification(self, notif: dict[str, Any]) -> dict[str, Any]:
        if self.is_aws:
            self._require_aws_ready()
            try:
                self.tables["notifications"].put_item(Item=to_ddb_value(notif))
                return notif
            except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                raise ServiceUnavailableError(f"DynamoDB put_notification failed: {exc}") from exc
        with self._lock:
            data = self._read_demo_unlocked()
            data["notifications"].append(notif)
            # Keep local log bounded cleanly while retaining history
            if len(data["notifications"]) > 250:
                data["notifications"] = data["notifications"][-250:]
            self._write_demo_unlocked(data)
            return copy.deepcopy(notif)

    def status_summary(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "requested_mode": REQUESTED_MODE,
            "mode_label": "AWS Cloud Mode (DynamoDB + SNS)" if self.is_aws else "Local Demo Mode",
            "mode_reason": self.mode_reason,
            "aws_region": AWS_REGION,
            "boto3_available": BOTO3_AVAILABLE,
            "aws_configured": self.aws_configured,
            "aws_tables_ready": self.aws_tables_ready,
            "sns_topic_configured": bool(SNS_TOPIC_ARN),
            "sns_topic_arn": SNS_TOPIC_ARN or None,
            "tables": {
                "routes": DDB_ROUTES_TABLE,
                "buses": DDB_BUSES_TABLE,
                "alerts": DDB_ALERTS_TABLE,
                "subscriptions": DDB_SUBSCRIPTIONS_TABLE,
                "notifications": DDB_NOTIFICATIONS_TABLE,
            },
            "demo_data_path": str(DEMO_DATA_PATH.relative_to(BASE_DIR)) if not self.is_aws else None,
            "last_error": self.last_error,
            "timestamp": utc_now_iso(),
        }


# ---------------------------------------------------------------------------
# Notification Service (Amazon SNS + Local Simulation)
# ---------------------------------------------------------------------------
class NotificationService:
    def __init__(self, data_store: RouteXStore) -> None:
        self.store = data_store

    def dispatch_event(
        self,
        *,
        event_type: str,
        route_id: str,
        severity: str,
        subject: str,
        message: str,
        alert_id: str | None = None,
        override_recipient: str | None = None,
        override_channel: str | None = None,
    ) -> list[dict[str, Any]]:
        """Publish notification via Amazon SNS in AWS mode or simulate locally in Demo mode."""
        logs: list[dict[str, Any]] = []
        now = utc_now_iso()

        if override_recipient:
            targets = [
                {
                    "contact": override_recipient,
                    "channel": override_channel or "EMAIL",
                    "subscriber_name": "Subscriber",
                }
            ]
        else:
            subs = self.store.list_subscriptions()
            ev_rank = SEVERITY_RANK.get(severity, 1)
            targets = [
                s
                for s in subs
                if s.get("active", True)
                and s.get("route_id") in {route_id, "ALL"}
                and (
                    event_type == "ALERT_RESOLVED"
                    or ev_rank >= SEVERITY_RANK.get(s.get("min_severity", "INFO"), 1)
                )
            ]

        # Always publish at least one topic broadcast record if no subscriber matches
        if self.store.is_aws:
            sns_msg_id = None
            sns_status = "AWS_SNS_SKIPPED"
            if SNS_TOPIC_ARN and self.store.sns_client is not None:
                try:
                    resp = self.store.sns_client.publish(
                        TopicArn=SNS_TOPIC_ARN,
                        Subject=subject[:100],
                        Message=message,
                        MessageAttributes={
                            "route_id": {"DataType": "String", "StringValue": str(route_id)},
                            "severity": {"DataType": "String", "StringValue": str(severity)},
                            "event_type": {"DataType": "String", "StringValue": str(event_type)},
                        },
                    )
                    sns_msg_id = resp.get("MessageId")
                    sns_status = "SNS_PUBLISHED"
                    logger.info("Published SNS notification %s for %s", sns_msg_id, route_id)
                except (ClientError, NoCredentialsError, BotoCoreError) as exc:
                    sns_status = "SNS_FAILED"
                    logger.error("SNS publish error: %s", exc)
                    self.store.last_error = f"SNS publish error: {exc}"
            else:
                sns_status = "SNS_TOPIC_NOT_CONFIGURED"

            if not targets:
                entry = {
                    "notification_id": short_id("NTF"),
                    "alert_id": alert_id or "",
                    "route_id": route_id,
                    "channel": "SNS_TOPIC",
                    "recipient": SNS_TOPIC_ARN or "Unconfigured SNS Topic",
                    "subject": subject,
                    "message": message,
                    "event_type": event_type,
                    "severity": severity,
                    "status": sns_status,
                    "mode": "AWS_SNS",
                    "sns_message_id": sns_msg_id or "",
                    "sent_at": now,
                }
                self.store.put_notification(entry)
                logs.append(entry)
            else:
                for t in targets:
                    entry = {
                        "notification_id": short_id("NTF"),
                        "alert_id": alert_id or "",
                        "route_id": route_id,
                        "channel": t.get("channel", "EMAIL"),
                        "recipient": t.get("contact", ""),
                        "subject": subject,
                        "message": message,
                        "event_type": event_type,
                        "severity": severity,
                        "status": sns_status,
                        "mode": "AWS_SNS",
                        "sns_message_id": sns_msg_id or "",
                        "sent_at": now,
                    }
                    self.store.put_notification(entry)
                    logs.append(entry)
        else:
            # Local Demo Mode: simulate Amazon SNS publish & per-subscriber fan-out
            if not targets:
                entry = {
                    "notification_id": short_id("NTF"),
                    "alert_id": alert_id or "",
                    "route_id": route_id,
                    "channel": "SNS_TOPIC",
                    "recipient": f"topic:routex-alerts ({route_id})",
                    "subject": subject,
                    "message": message,
                    "event_type": event_type,
                    "severity": severity,
                    "status": "SIMULATED_SENT",
                    "mode": "LOCAL_DEMO",
                    "sns_message_id": f"sim-sns-{uuid.uuid4().hex[:10]}",
                    "sent_at": now,
                }
                self.store.put_notification(entry)
                logs.append(entry)
                logger.info("[LOCAL SNS SIM] %s -> %s", entry["sns_message_id"], subject)
            else:
                for t in targets:
                    entry = {
                        "notification_id": short_id("NTF"),
                        "alert_id": alert_id or "",
                        "route_id": route_id,
                        "channel": t.get("channel", "EMAIL"),
                        "recipient": t.get("contact", ""),
                        "subject": subject,
                        "message": message,
                        "event_type": event_type,
                        "severity": severity,
                        "status": "SIMULATED_SENT",
                        "mode": "LOCAL_DEMO",
                        "sns_message_id": f"sim-sns-{uuid.uuid4().hex[:10]}",
                        "sent_at": now,
                    }
                    self.store.put_notification(entry)
                    logs.append(entry)
                    logger.info(
                        "[LOCAL SNS SIM] %s (%s -> %s) %s",
                        entry["sns_message_id"],
                        entry["channel"],
                        entry["recipient"],
                        subject,
                    )
        return logs


store = RouteXStore()
notifier = NotificationService(store)


# ---------------------------------------------------------------------------
# Error Handlers
# ---------------------------------------------------------------------------
@app.errorhandler(ServiceUnavailableError)
def handle_service_unavailable(err: ServiceUnavailableError):
    return error_response(str(err), status=503)


@app.errorhandler(ValueError)
def handle_value_error(err: ValueError):
    return error_response(str(err), status=400)


@app.errorhandler(404)
def handle_not_found(err):
    if request.path.startswith("/api/"):
        return error_response("API endpoint not found.", status=404)
    return render_template("index.html", active_page="overview"), 404


@app.errorhandler(500)
def handle_internal_error(err):
    logger.exception("Unhandled server error: %s", err)
    if request.path.startswith("/api/"):
        return error_response("Internal server error.", status=500)
    return "Internal server error", 500


@app.context_processor
def inject_globals():
    return {
        "runtime_mode": store.mode,
        "runtime_mode_label": "AWS Cloud" if store.is_aws else "Local Demo",
        "aws_region": AWS_REGION,
    }


# ---------------------------------------------------------------------------
# Frontend Page Routes
# ---------------------------------------------------------------------------
@app.route("/")
def page_overview():
    return render_template("index.html", active_page="overview")


@app.route("/routes")
def page_routes():
    return render_template("routes.html", active_page="routes")


@app.route("/alerts")
def page_alerts():
    return render_template("alerts.html", active_page="alerts")


@app.route("/fleet")
def page_fleet():
    return render_template("fleet.html", active_page="fleet")


@app.route("/subscriptions")
def page_subscriptions():
    return render_template("subscriptions.html", active_page="subscriptions")


@app.route("/admin")
def page_admin():
    return render_template("admin.html", active_page="admin")


# ---------------------------------------------------------------------------
# System & Dashboard APIs
# ---------------------------------------------------------------------------
@app.route("/api/health", methods=["GET"])
def api_health():
    return jsonify({"ok": True, "service": "routex", "mode": store.mode, "timestamp": utc_now_iso()})


@app.route("/api/system/status", methods=["GET"])
def api_system_status():
    info = store.status_summary()
    try:
        info["counts"] = {
            "routes": len(store.list_routes()),
            "buses": len(store.list_buses()),
            "alerts_active": sum(1 for a in store.list_alerts() if a.get("status") == "ACTIVE"),
            "alerts_total": len(store.list_alerts()),
            "subscriptions": len(store.list_subscriptions()),
            "notifications": len(store.list_notifications(limit=250)),
        }
    except ServiceUnavailableError as exc:
        info["counts"] = {}
        info["last_error"] = str(exc)
    return jsonify({"ok": True, "data": info})


@app.route("/api/dashboard", methods=["GET"])
def api_dashboard():
    routes = store.list_routes()
    buses = store.list_buses()
    alerts = store.list_alerts()
    subscriptions = store.list_subscriptions()
    notifications = store.list_notifications(limit=15)

    routes_by_id = {r["route_id"]: r for r in routes}
    enriched_buses = [enrich_bus(b, routes_by_id) for b in buses]

    in_service = [b for b in buses if b.get("status") in {"ON_TIME", "DELAYED"}]
    on_time = [b for b in buses if b.get("status") == "ON_TIME"]
    delayed = [b for b in buses if b.get("status") == "DELAYED"]
    breakdown = [b for b in buses if b.get("status") == "BREAKDOWN"]
    active_alerts = [a for a in alerts if a.get("status") == "ACTIVE"]

    on_time_rate = round((len(on_time) / len(in_service)) * 100) if in_service else 0
    avg_delay = (
        round(sum(float(b.get("delay_mins", 0)) for b in in_service) / len(in_service), 1)
        if in_service
        else 0.0
    )

    route_summaries = []
    for r in routes:
        r_buses = [b for b in enriched_buses if b.get("route_id") == r["route_id"]]
        r_alerts = [a for a in active_alerts if a.get("route_id") in {r["route_id"], "ALL"}]
        route_summaries.append(
            {
                **r,
                "active_bus_count": sum(1 for b in r_buses if b.get("status") in {"ON_TIME", "DELAYED"}),
                "total_bus_count": len(r_buses),
                "delayed_bus_count": sum(1 for b in r_buses if b.get("status") == "DELAYED"),
                "active_alert_count": len(r_alerts),
                "stops_with_eta": compute_route_etas(r, r_buses),
            }
        )

    return jsonify(
        {
            "ok": True,
            "data": {
                "system": store.status_summary(),
                "kpis": {
                    "total_routes": len(routes),
                    "active_routes": sum(1 for r in routes if r.get("status") == "ACTIVE"),
                    "total_buses": len(buses),
                    "buses_in_service": len(in_service),
                    "buses_on_time": len(on_time),
                    "buses_delayed": len(delayed),
                    "buses_breakdown": len(breakdown),
                    "on_time_rate": on_time_rate,
                    "avg_delay_mins": avg_delay,
                    "active_alerts": len(active_alerts),
                    "active_subscriptions": sum(1 for s in subscriptions if s.get("active", True)),
                    "total_notifications": len(store.list_notifications(limit=250)),
                },
                "routes": route_summaries,
                "buses": enriched_buses,
                "alerts": active_alerts[:8],
                "all_alerts_count": len(alerts),
                "recent_notifications": notifications[:8],
            },
        }
    )


# ---------------------------------------------------------------------------
# Routes REST API
# ---------------------------------------------------------------------------
def validate_stops_input(raw_stops: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_stops, list) or len(raw_stops) < 2:
        raise ValueError("A route must include at least 2 stops.")
    cleaned: list[dict[str, Any]] = []
    for idx, s in enumerate(raw_stops):
        if not isinstance(s, dict):
            raise ValueError(f"Stop #{idx + 1} must be an object.")
        name = sanitize_str(s.get("name"), f"stops[{idx}].name", max_len=80, required=True)
        stop_id = sanitize_str(s.get("stop_id") or f"STP-{uuid.uuid4().hex[:4].upper()}", "stop_id", max_len=24)
        x = sanitize_float(s.get("x"), f"stops[{idx}].x", 30, 970, default=120 + idx * 140)
        y = sanitize_float(s.get("y"), f"stops[{idx}].y", 30, 590, default=300)
        lat = sanitize_float(s.get("lat"), f"stops[{idx}].lat", -90, 90, default=round(12.97 + (300 - y) * 0.00014, 4))
        lng = sanitize_float(s.get("lng"), f"stops[{idx}].lng", -180, 180, default=round(77.59 + (x - 460) * 0.00012, 4))
        offset_mins = sanitize_int(s.get("offset_mins"), f"stops[{idx}].offset_mins", 0, 240, default=idx * 8)
        landmark = sanitize_str(s.get("landmark"), f"stops[{idx}].landmark", max_len=100)
        cleaned.append(
            {
                "stop_id": stop_id,
                "name": name,
                "x": x,
                "y": y,
                "lat": lat,
                "lng": lng,
                "offset_mins": offset_mins,
                "landmark": landmark,
            }
        )
    return cleaned


@app.route("/api/routes", methods=["GET"])
def api_list_routes():
    query = request.args.get("q", "").strip().lower()
    status_filter = request.args.get("status", "").strip().upper()

    routes = store.list_routes()
    buses = store.list_buses()
    alerts = [a for a in store.list_alerts() if a.get("status") == "ACTIVE"]

    results = []
    for r in routes:
        if status_filter and r.get("status") != status_filter:
            continue
        if query:
            haystack = " ".join(
                [
                    str(r.get("code", "")),
                    str(r.get("name", "")),
                    str(r.get("origin", "")),
                    str(r.get("destination", "")),
                    " ".join(s.get("name", "") for s in r.get("stops", [])),
                ]
            ).lower()
            if query not in haystack:
                continue
        r_buses = [b for b in buses if b.get("route_id") == r["route_id"]]
        r_alerts = [a for a in alerts if a.get("route_id") in {r["route_id"], "ALL"}]
        results.append(
            {
                **r,
                "bus_count": len(r_buses),
                "active_bus_count": sum(1 for b in r_buses if b.get("status") in {"ON_TIME", "DELAYED"}),
                "active_alert_count": len(r_alerts),
                "stops_with_eta": compute_route_etas(r, r_buses),
            }
        )
    return jsonify({"ok": True, "data": results})


@app.route("/api/routes/<route_id>", methods=["GET"])
def api_get_route(route_id: str):
    route = store.get_route(route_id)
    if not route:
        return error_response(f"Route '{route_id}' not found.", status=404)
    routes_by_id = {route_id: route}
    buses = [enrich_bus(b, routes_by_id) for b in store.list_buses() if b.get("route_id") == route_id]
    alerts = [a for a in store.list_alerts() if a.get("route_id") in {route_id, "ALL"}]
    return jsonify(
        {
            "ok": True,
            "data": {
                **route,
                "stops_with_eta": compute_route_etas(route, buses),
                "buses": buses,
                "alerts": alerts,
            },
        }
    )


@app.route("/api/routes", methods=["POST"])
def api_create_route():
    body = parse_json_body()
    code = sanitize_str(body.get("code"), "code", max_len=16, required=True).upper()
    name = sanitize_str(body.get("name"), "name", max_len=80, required=True)
    color = sanitize_str(body.get("color") or "#0284c7", "color", max_len=10)
    if not HEX_COLOR_RE.match(color):
        raise ValueError("Field 'color' must be a valid 6-digit hex color like #0284c7.")
    status = sanitize_str(body.get("status") or "ACTIVE", "status", max_len=20).upper()
    if status not in VALID_ROUTE_STATUSES:
        raise ValueError(f"Invalid route status '{status}'. Allowed: {sorted(VALID_ROUTE_STATUSES)}")
    freq = sanitize_int(body.get("frequency_mins"), "frequency_mins", 2, 120, default=12)
    fare = sanitize_float(body.get("fare"), "fare", 0.0, 100.0, default=2.5)
    distance_km = sanitize_float(body.get("distance_km"), "distance_km", 0.5, 250.0, default=10.0)
    operating_hours = sanitize_str(body.get("operating_hours") or "06:00 - 22:30", "operating_hours", max_len=40)

    raw_stops = body.get("stops")
    if isinstance(raw_stops, str):
        stop_names = [s.strip() for s in raw_stops.split(",") if s.strip()]
        if len(stop_names) < 2:
            raise ValueError("Provide at least 2 comma-separated stop names.")
        step_x = 760.0 / max(1, len(stop_names) - 1)
        raw_stops = [
            {
                "name": sname,
                "x": round(120 + i * step_x, 1),
                "y": round(300 + (i % 2 * 60 - 30), 1),
                "offset_mins": i * 8,
            }
            for i, sname in enumerate(stop_names)
        ]
    stops = validate_stops_input(raw_stops)

    origin = sanitize_str(body.get("origin") or stops[0]["name"], "origin", max_len=80)
    destination = sanitize_str(body.get("destination") or stops[-1]["name"], "destination", max_len=80)

    route_id = f"RT-{code}"
    if store.get_route(route_id):
        route_id = short_id("RT")

    now = utc_now_iso()
    route = {
        "route_id": route_id,
        "code": code,
        "name": name,
        "origin": origin,
        "destination": destination,
        "color": color,
        "frequency_mins": freq,
        "status": status,
        "operating_hours": operating_hours,
        "fare": fare,
        "distance_km": distance_km,
        "stops": stops,
        "created_at": now,
        "updated_at": now,
    }
    store.put_route(route)
    return jsonify({"ok": True, "data": route, "message": f"Route {code} created."}), 201


@app.route("/api/routes/<route_id>", methods=["PUT"])
def api_update_route(route_id: str):
    existing = store.get_route(route_id)
    if not existing:
        return error_response(f"Route '{route_id}' not found.", status=404)
    body = parse_json_body()

    if "code" in body:
        existing["code"] = sanitize_str(body["code"], "code", max_len=16, required=True).upper()
    if "name" in body:
        existing["name"] = sanitize_str(body["name"], "name", max_len=80, required=True)
    if "color" in body:
        color = sanitize_str(body["color"], "color", max_len=10, required=True)
        if not HEX_COLOR_RE.match(color):
            raise ValueError("Field 'color' must be a valid hex color.")
        existing["color"] = color
    if "status" in body:
        st = sanitize_str(body["status"], "status", max_len=20, required=True).upper()
        if st not in VALID_ROUTE_STATUSES:
            raise ValueError(f"Invalid route status '{st}'.")
        existing["status"] = st
    if "frequency_mins" in body:
        existing["frequency_mins"] = sanitize_int(body["frequency_mins"], "frequency_mins", 2, 120)
    if "fare" in body:
        existing["fare"] = sanitize_float(body["fare"], "fare", 0.0, 100.0)
    if "distance_km" in body:
        existing["distance_km"] = sanitize_float(body["distance_km"], "distance_km", 0.5, 250.0)
    if "operating_hours" in body:
        existing["operating_hours"] = sanitize_str(body["operating_hours"], "operating_hours", max_len=40)
    if "stops" in body and body["stops"] is not None:
        raw_stops = body["stops"]
        if isinstance(raw_stops, str):
            stop_names = [s.strip() for s in raw_stops.split(",") if s.strip()]
            step_x = 760.0 / max(1, len(stop_names) - 1)
            raw_stops = [
                {
                    "name": sname,
                    "x": round(120 + i * step_x, 1),
                    "y": round(300 + (i % 2 * 60 - 30), 1),
                    "offset_mins": i * 8,
                }
                for i, sname in enumerate(stop_names)
            ]
        existing["stops"] = validate_stops_input(raw_stops)
        existing["origin"] = existing["stops"][0]["name"]
        existing["destination"] = existing["stops"][-1]["name"]
    if "origin" in body:
        existing["origin"] = sanitize_str(body["origin"], "origin", max_len=80, required=True)
    if "destination" in body:
        existing["destination"] = sanitize_str(body["destination"], "destination", max_len=80, required=True)

    existing["updated_at"] = utc_now_iso()
    store.put_route(existing)
    return jsonify({"ok": True, "data": existing, "message": f"Route {existing['code']} updated."})


@app.route("/api/routes/<route_id>", methods=["DELETE"])
def api_delete_route(route_id: str):
    if not store.delete_route(route_id):
        return error_response(f"Route '{route_id}' not found.", status=404)
    return jsonify({"ok": True, "message": f"Route '{route_id}' deleted."})


# ---------------------------------------------------------------------------
# Buses / Fleet REST API
# ---------------------------------------------------------------------------
@app.route("/api/buses", methods=["GET"])
def api_list_buses():
    route_filter = request.args.get("route_id", "").strip()
    status_filter = request.args.get("status", "").strip().upper()
    routes_by_id = {r["route_id"]: r for r in store.list_routes()}
    buses = store.list_buses()

    out = []
    for b in buses:
        if route_filter and b.get("route_id") != route_filter:
            continue
        if status_filter and b.get("status") != status_filter:
            continue
        out.append(enrich_bus(b, routes_by_id))
    return jsonify({"ok": True, "data": out})


@app.route("/api/buses/<bus_id>", methods=["GET"])
def api_get_bus(bus_id: str):
    bus = store.get_bus(bus_id)
    if not bus:
        return error_response(f"Bus '{bus_id}' not found.", status=404)
    routes_by_id = {r["route_id"]: r for r in store.list_routes()}
    return jsonify({"ok": True, "data": enrich_bus(bus, routes_by_id)})


@app.route("/api/buses", methods=["POST"])
def api_create_bus():
    body = parse_json_body()
    fleet_number = sanitize_str(body.get("fleet_number"), "fleet_number", max_len=24, required=True).upper()
    plate_number = sanitize_str(body.get("plate_number") or f"MC-{random.randint(10,99)}-BX-{random.randint(1000,9999)}", "plate_number", max_len=24)
    route_id = sanitize_str(body.get("route_id"), "route_id", max_len=32, required=True)
    route = store.get_route(route_id)
    if not route:
        raise ValueError(f"Assigned route '{route_id}' does not exist.")
    driver_name = sanitize_str(body.get("driver_name"), "driver_name", max_len=60, required=True)
    status = sanitize_str(body.get("status") or "ON_TIME", "status", max_len=20).upper()
    if status not in VALID_BUS_STATUSES:
        raise ValueError(f"Invalid bus status '{status}'.")
    occupancy = sanitize_str(body.get("occupancy") or "LOW", "occupancy", max_len=20).upper()
    if occupancy not in VALID_OCCUPANCIES:
        raise ValueError(f"Invalid occupancy '{occupancy}'.")
    direction = sanitize_str(body.get("direction") or "OUTBOUND", "direction", max_len=20).upper()
    if direction not in VALID_DIRECTIONS:
        raise ValueError(f"Invalid direction '{direction}'.")
    stop_idx = sanitize_int(body.get("current_stop_index"), "current_stop_index", 0, max(0, len(route.get("stops", [])) - 1), default=0)
    progress = sanitize_float(body.get("progress"), "progress", 0.0, 1.0, default=0.0)
    delay_mins = sanitize_int(body.get("delay_mins"), "delay_mins", 0, 180, default=0)
    speed_kmh = sanitize_int(body.get("speed_kmh"), "speed_kmh", 0, 110, default=30 if status == "ON_TIME" else (12 if status == "DELAYED" else 0))
    capacity = sanitize_int(body.get("capacity"), "capacity", 10, 150, default=50)
    fuel_pct = sanitize_int(body.get("fuel_or_battery_pct"), "fuel_or_battery_pct", 0, 100, default=85)

    bus = {
        "bus_id": short_id("BUS"),
        "fleet_number": fleet_number,
        "plate_number": plate_number,
        "route_id": route_id,
        "driver_name": driver_name,
        "status": status,
        "current_stop_index": stop_idx,
        "direction": direction,
        "progress": progress,
        "x": 460.0,
        "y": 310.0,
        "lat": 12.9716,
        "lng": 77.5946,
        "speed_kmh": speed_kmh,
        "occupancy": occupancy,
        "delay_mins": delay_mins,
        "capacity": capacity,
        "fuel_or_battery_pct": fuel_pct,
        "last_updated": utc_now_iso(),
    }
    interpolate_bus_position(bus, route)
    store.put_bus(bus)
    return jsonify(
        {
            "ok": True,
            "data": enrich_bus(bus, {route_id: route}),
            "message": f"Bus {fleet_number} deployed on Route {route['code']}.",
        }
    ), 201


@app.route("/api/buses/<bus_id>", methods=["PUT"])
def api_update_bus(bus_id: str):
    existing = store.get_bus(bus_id)
    if not existing:
        return error_response(f"Bus '{bus_id}' not found.", status=404)
    body = parse_json_body()
    old_status = existing.get("status")
    old_delay = int(existing.get("delay_mins", 0))

    if "fleet_number" in body:
        existing["fleet_number"] = sanitize_str(body["fleet_number"], "fleet_number", max_len=24, required=True).upper()
    if "plate_number" in body:
        existing["plate_number"] = sanitize_str(body["plate_number"], "plate_number", max_len=24)
    if "route_id" in body:
        rid = sanitize_str(body["route_id"], "route_id", max_len=32, required=True)
        if not store.get_route(rid):
            raise ValueError(f"Assigned route '{rid}' does not exist.")
        existing["route_id"] = rid
    if "driver_name" in body:
        existing["driver_name"] = sanitize_str(body["driver_name"], "driver_name", max_len=60, required=True)
    if "status" in body:
        st = sanitize_str(body["status"], "status", max_len=20, required=True).upper()
        if st not in VALID_BUS_STATUSES:
            raise ValueError(f"Invalid bus status '{st}'.")
        existing["status"] = st
    if "occupancy" in body:
        occ = sanitize_str(body["occupancy"], "occupancy", max_len=20, required=True).upper()
        if occ not in VALID_OCCUPANCIES:
            raise ValueError(f"Invalid occupancy '{occ}'.")
        existing["occupancy"] = occ
    if "direction" in body:
        dr = sanitize_str(body["direction"], "direction", max_len=20, required=True).upper()
        if dr not in VALID_DIRECTIONS:
            raise ValueError(f"Invalid direction '{dr}'.")
        existing["direction"] = dr
    if "delay_mins" in body:
        existing["delay_mins"] = sanitize_int(body["delay_mins"], "delay_mins", 0, 180)
    if "speed_kmh" in body:
        existing["speed_kmh"] = sanitize_int(body["speed_kmh"], "speed_kmh", 0, 110)
    if "capacity" in body:
        existing["capacity"] = sanitize_int(body["capacity"], "capacity", 10, 150)
    if "fuel_or_battery_pct" in body:
        existing["fuel_or_battery_pct"] = sanitize_int(body["fuel_or_battery_pct"], "fuel_or_battery_pct", 0, 100)
    if "current_stop_index" in body:
        existing["current_stop_index"] = sanitize_int(body["current_stop_index"], "current_stop_index", 0, 50)
    if "progress" in body:
        existing["progress"] = sanitize_float(body["progress"], "progress", 0.0, 1.0)

    if existing.get("status") in {"BREAKDOWN", "MAINTENANCE", "OFFLINE"}:
        existing["speed_kmh"] = 0
    elif existing.get("status") == "ON_TIME" and "delay_mins" not in body:
        existing["delay_mins"] = 0

    route = store.get_route(existing["route_id"])
    if route:
        interpolate_bus_position(existing, route)
    existing["last_updated"] = utc_now_iso()
    store.put_bus(existing)

    # Automatic operational alert + SNS dispatch on breakdown or major new delay
    auto_alert = None
    notifications = []
    if route:
        new_status = existing.get("status")
        new_delay = int(existing.get("delay_mins", 0))
        if new_status == "BREAKDOWN" and old_status != "BREAKDOWN":
            stop_name = route["stops"][existing["current_stop_index"]]["name"] if route.get("stops") else "en route"
            now = utc_now_iso()
            auto_alert = {
                "alert_id": short_id("ALT"),
                "route_id": route["route_id"],
                "severity": "CRITICAL",
                "title": f"Bus {existing['fleet_number']} Breakdown near {stop_name}",
                "message": f"Vehicle {existing['fleet_number']} reported a mechanical breakdown near {stop_name}. Backup coach dispatch requested.",
                "affected_stops": [stop_name],
                "status": "ACTIVE",
                "eta_impact_mins": max(15, new_delay),
                "reported_by": "Fleet Telemetry Auto-Alert",
                "created_at": now,
                "updated_at": now,
                "resolved_at": None,
            }
            store.put_alert(auto_alert)
            notifications = notifier.dispatch_event(
                event_type="ALERT_CREATED",
                route_id=route["route_id"],
                severity="CRITICAL",
                subject=f"[RouteX CRITICAL] Route {route['code']} - {auto_alert['title']}",
                message=auto_alert["message"],
                alert_id=auto_alert["alert_id"],
            )
        elif new_status == "DELAYED" and new_delay >= 10 and (old_status != "DELAYED" or old_delay < 10):
            stop_name = route["stops"][existing["current_stop_index"]]["name"] if route.get("stops") else "en route"
            now = utc_now_iso()
            auto_alert = {
                "alert_id": short_id("ALT"),
                "route_id": route["route_id"],
                "severity": "DELAY",
                "title": f"Route {route['code']} Delay (+{new_delay}m) near {stop_name}",
                "message": f"Bus {existing['fleet_number']} is running {new_delay} minutes behind schedule near {stop_name}.",
                "affected_stops": [stop_name],
                "status": "ACTIVE",
                "eta_impact_mins": new_delay,
                "reported_by": "Fleet Telemetry Auto-Alert",
                "created_at": now,
                "updated_at": now,
                "resolved_at": None,
            }
            store.put_alert(auto_alert)
            notifications = notifier.dispatch_event(
                event_type="ALERT_CREATED",
                route_id=route["route_id"],
                severity="DELAY",
                subject=f"[RouteX DELAY] Route {route['code']} (+{new_delay}m)",
                message=auto_alert["message"],
                alert_id=auto_alert["alert_id"],
            )

    routes_by_id = {route["route_id"]: route} if route else {}
    return jsonify(
        {
            "ok": True,
            "data": enrich_bus(existing, routes_by_id),
            "auto_alert": auto_alert,
            "notifications_sent": len(notifications),
            "message": f"Bus {existing['fleet_number']} updated.",
        }
    )


@app.route("/api/buses/<bus_id>", methods=["DELETE"])
def api_delete_bus(bus_id: str):
    if not store.delete_bus(bus_id):
        return error_response(f"Bus '{bus_id}' not found.", status=404)
    return jsonify({"ok": True, "message": f"Bus '{bus_id}' removed from fleet."})


@app.route("/api/buses/simulate", methods=["POST"])
def api_simulate_fleet():
    """Advance all in-service buses realistically along their route polylines."""
    routes_by_id = {r["route_id"]: r for r in store.list_routes()}
    buses = store.list_buses()
    updated_buses: list[dict[str, Any]] = []
    now = utc_now_iso()

    for bus in buses:
        route = routes_by_id.get(bus.get("route_id", ""))
        if not route or not route.get("stops") or len(route["stops"]) < 2:
            continue
        status = bus.get("status", "ON_TIME")
        if status not in {"ON_TIME", "DELAYED"}:
            continue

        step = random.uniform(0.14, 0.28) if status == "ON_TIME" else random.uniform(0.06, 0.14)
        idx = int(bus.get("current_stop_index", 0))
        direction = bus.get("direction", "OUTBOUND")
        prog = float(bus.get("progress", 0.0)) + step
        last_idx = len(route["stops"]) - 1

        if prog >= 1.0:
            prog = prog - 1.0
            if direction == "OUTBOUND":
                if idx + 1 >= last_idx:
                    idx = last_idx
                    direction = "INBOUND"
                else:
                    idx += 1
            else:
                if idx - 1 <= 0:
                    idx = 0
                    direction = "OUTBOUND"
                else:
                    idx -= 1

        bus["current_stop_index"] = idx
        bus["direction"] = direction
        bus["progress"] = round(min(0.99, prog), 3)

        if status == "ON_TIME":
            bus["speed_kmh"] = random.randint(24, 42)
            bus["delay_mins"] = max(0, int(bus.get("delay_mins", 0)) + random.choice([-1, 0, 0, 1]))
            if bus["delay_mins"] > 4:
                bus["delay_mins"] = 3
        else:
            bus["speed_kmh"] = random.randint(8, 20)
            bus["delay_mins"] = max(6, min(28, int(bus.get("delay_mins", 10)) + random.choice([-1, 0, 1])))

        interpolate_bus_position(bus, route)
        bus["last_updated"] = now
        updated_buses.append(bus)

    if updated_buses:
        store.put_buses_batch(updated_buses)

    all_enriched = [enrich_bus(b, routes_by_id) for b in store.list_buses()]
    return jsonify(
        {
            "ok": True,
            "data": all_enriched,
            "updated_count": len(updated_buses),
            "timestamp": now,
        }
    )


# ---------------------------------------------------------------------------
# Service Alerts & Incident Reporting API
# ---------------------------------------------------------------------------
@app.route("/api/alerts", methods=["GET"])
def api_list_alerts():
    status_filter = request.args.get("status", "").strip().upper()
    severity_filter = request.args.get("severity", "").strip().upper()
    route_filter = request.args.get("route_id", "").strip()

    routes_by_id = {r["route_id"]: r for r in store.list_routes()}
    alerts = store.list_alerts()
    out = []
    for a in alerts:
        if status_filter and a.get("status") != status_filter:
            continue
        if severity_filter and a.get("severity") != severity_filter:
            continue
        if route_filter and a.get("route_id") != route_filter:
            continue
        route = routes_by_id.get(a.get("route_id", ""))
        out.append(
            {
                **a,
                "route_code": "ALL" if a.get("route_id") == "ALL" else (route.get("code", "—") if route else "—"),
                "route_name": "City-Wide Network" if a.get("route_id") == "ALL" else (route.get("name", "Unknown") if route else "Unknown"),
                "route_color": "#475569" if a.get("route_id") == "ALL" else (route.get("color", "#64748b") if route else "#64748b"),
            }
        )
    return jsonify({"ok": True, "data": out})


@app.route("/api/alerts/<alert_id>", methods=["GET"])
def api_get_alert(alert_id: str):
    alert = store.get_alert(alert_id)
    if not alert:
        return error_response(f"Alert '{alert_id}' not found.", status=404)
    return jsonify({"ok": True, "data": alert})


@app.route("/api/alerts", methods=["POST"])
def api_create_alert():
    body = parse_json_body()
    route_id = sanitize_str(body.get("route_id") or "ALL", "route_id", max_len=32, required=True)
    route = None
    if route_id != "ALL":
        route = store.get_route(route_id)
        if not route:
            raise ValueError(f"Route '{route_id}' does not exist.")
    severity = sanitize_str(body.get("severity") or "DELAY", "severity", max_len=20).upper()
    if severity not in VALID_ALERT_SEVERITIES:
        raise ValueError(f"Invalid severity '{severity}'. Allowed: {sorted(VALID_ALERT_SEVERITIES)}")
    title = sanitize_str(body.get("title"), "title", max_len=120, required=True)
    message = sanitize_str(body.get("message"), "message", max_len=600, required=True)
    reported_by = sanitize_str(body.get("reported_by") or "Dispatch Operations", "reported_by", max_len=80)
    eta_impact = sanitize_int(body.get("eta_impact_mins"), "eta_impact_mins", 0, 240, default=0)

    raw_stops = body.get("affected_stops", [])
    if isinstance(raw_stops, str):
        affected_stops = [s.strip() for s in raw_stops.split(",") if s.strip()]
    elif isinstance(raw_stops, list):
        affected_stops = [str(s).strip() for s in raw_stops if str(s).strip()]
    else:
        affected_stops = []

    now = utc_now_iso()
    alert = {
        "alert_id": short_id("ALT"),
        "route_id": route_id,
        "severity": severity,
        "title": title,
        "message": message,
        "affected_stops": affected_stops[:12],
        "status": "ACTIVE",
        "eta_impact_mins": eta_impact,
        "reported_by": reported_by,
        "created_at": now,
        "updated_at": now,
        "resolved_at": None,
    }
    store.put_alert(alert)

    route_label = f"Route {route['code']}" if route else "All Routes"
    notifications = notifier.dispatch_event(
        event_type="ALERT_CREATED",
        route_id=route_id,
        severity=severity,
        subject=f"[RouteX {severity}] {route_label} - {title}",
        message=f"{message}" + (f" (Estimated impact: +{eta_impact} min)" if eta_impact else ""),
        alert_id=alert["alert_id"],
    )

    return jsonify(
        {
            "ok": True,
            "data": alert,
            "notifications": notifications,
            "notifications_sent": len(notifications),
            "message": f"Alert broadcast to {len(notifications)} notification target(s).",
        }
    ), 201


@app.route("/api/alerts/<alert_id>", methods=["PUT"])
def api_update_alert(alert_id: str):
    existing = store.get_alert(alert_id)
    if not existing:
        return error_response(f"Alert '{alert_id}' not found.", status=404)
    body = parse_json_body()
    if "title" in body:
        existing["title"] = sanitize_str(body["title"], "title", max_len=120, required=True)
    if "message" in body:
        existing["message"] = sanitize_str(body["message"], "message", max_len=600, required=True)
    if "severity" in body:
        sev = sanitize_str(body["severity"], "severity", max_len=20, required=True).upper()
        if sev not in VALID_ALERT_SEVERITIES:
            raise ValueError(f"Invalid severity '{sev}'.")
        existing["severity"] = sev
    if "eta_impact_mins" in body:
        existing["eta_impact_mins"] = sanitize_int(body["eta_impact_mins"], "eta_impact_mins", 0, 240)
    if "affected_stops" in body:
        raw = body["affected_stops"]
        if isinstance(raw, str):
            existing["affected_stops"] = [s.strip() for s in raw.split(",") if s.strip()]
        elif isinstance(raw, list):
            existing["affected_stops"] = [str(s).strip() for s in raw if str(s).strip()]
    if "status" in body:
        st = sanitize_str(body["status"], "status", max_len=20, required=True).upper()
        if st not in VALID_ALERT_STATUSES:
            raise ValueError(f"Invalid status '{st}'.")
        existing["status"] = st
        existing["resolved_at"] = utc_now_iso() if st == "RESOLVED" else None

    existing["updated_at"] = utc_now_iso()
    store.put_alert(existing)
    return jsonify({"ok": True, "data": existing, "message": "Alert updated."})


@app.route("/api/alerts/<alert_id>/resolve", methods=["POST"])
def api_resolve_alert(alert_id: str):
    existing = store.get_alert(alert_id)
    if not existing:
        return error_response(f"Alert '{alert_id}' not found.", status=404)
    now = utc_now_iso()
    existing["status"] = "RESOLVED"
    existing["eta_impact_mins"] = 0
    existing["resolved_at"] = now
    existing["updated_at"] = now
    store.put_alert(existing)

    route = store.get_route(existing["route_id"]) if existing.get("route_id") != "ALL" else None
    route_label = f"Route {route['code']}" if route else "All Routes"
    notifications = notifier.dispatch_event(
        event_type="ALERT_RESOLVED",
        route_id=existing["route_id"],
        severity="INFO",
        subject=f"[RouteX RESOLVED] {route_label} - {existing['title']}",
        message=f"Service restored on {route_label}. Previous advisory '{existing['title']}' has been resolved.",
        alert_id=existing["alert_id"],
    )
    return jsonify(
        {
            "ok": True,
            "data": existing,
            "notifications_sent": len(notifications),
            "message": f"Alert resolved. Sent {len(notifications)} restoration notification(s).",
        }
    )


@app.route("/api/alerts/<alert_id>", methods=["DELETE"])
def api_delete_alert(alert_id: str):
    if not store.delete_alert(alert_id):
        return error_response(f"Alert '{alert_id}' not found.", status=404)
    return jsonify({"ok": True, "message": f"Alert '{alert_id}' deleted."})


@app.route("/api/incidents/report", methods=["POST"])
def api_report_incident():
    """Commuter-facing quick report endpoint that logs an advisory alert."""
    body = parse_json_body()
    route_id = sanitize_str(body.get("route_id"), "route_id", max_len=32, required=True)
    route = store.get_route(route_id)
    if not route:
        raise ValueError(f"Route '{route_id}' does not exist.")
    category = sanitize_str(body.get("category") or "DELAY", "category", max_len=32).upper()
    stop_name = sanitize_str(body.get("stop_name") or "", "stop_name", max_len=80)
    description = sanitize_str(body.get("description"), "description", max_len=400, required=True)
    reporter = sanitize_str(body.get("reporter_name") or "Commuter Report", "reporter_name", max_len=60)

    sev_map = {
        "CROWDING": "INFO",
        "DELAY": "DELAY",
        "DETOUR": "DETOUR",
        "MISSED_STOP": "WARNING",
        "BREAKDOWN": "CRITICAL",
        "SAFETY": "CRITICAL",
    }
    severity = sev_map.get(category, "WARNING")
    now = utc_now_iso()
    title = f"Rider Report: {category.replace('_', ' ').title()}" + (f" at {stop_name}" if stop_name else "")
    alert = {
        "alert_id": short_id("ALT"),
        "route_id": route_id,
        "severity": severity,
        "title": title,
        "message": description,
        "affected_stops": [stop_name] if stop_name else [],
        "status": "ACTIVE",
        "eta_impact_mins": 10 if severity in {"DELAY", "DETOUR"} else (20 if severity == "CRITICAL" else 0),
        "reported_by": f"Commuter ({reporter})",
        "created_at": now,
        "updated_at": now,
        "resolved_at": None,
    }
    store.put_alert(alert)
    notifications = notifier.dispatch_event(
        event_type="INCIDENT_REPORTED",
        route_id=route_id,
        severity=severity,
        subject=f"[RouteX {severity}] Route {route['code']} - {title}",
        message=f"Reported by {reporter}: {description}",
        alert_id=alert["alert_id"],
    )
    return jsonify(
        {
            "ok": True,
            "data": alert,
            "notifications_sent": len(notifications),
            "message": "Thank you! Incident report logged and dispatch notified.",
        }
    ), 201


# ---------------------------------------------------------------------------
# Subscriptions & SNS Notifications API
# ---------------------------------------------------------------------------
@app.route("/api/subscriptions", methods=["GET"])
def api_list_subscriptions():
    routes_by_id = {r["route_id"]: r for r in store.list_routes()}
    subs = store.list_subscriptions()
    out = []
    for s in subs:
        route = routes_by_id.get(s.get("route_id", ""))
        out.append(
            {
                **s,
                "route_code": "ALL" if s.get("route_id") == "ALL" else (route.get("code", "—") if route else "—"),
                "route_name": "All City Routes" if s.get("route_id") == "ALL" else (route.get("name", "Unknown") if route else "Unknown"),
                "route_color": "#475569" if s.get("route_id") == "ALL" else (route.get("color", "#64748b") if route else "#64748b"),
            }
        )
    return jsonify({"ok": True, "data": out})


@app.route("/api/subscriptions", methods=["POST"])
def api_create_subscription():
    body = parse_json_body()
    route_id = sanitize_str(body.get("route_id") or "ALL", "route_id", max_len=32, required=True)
    route = None
    if route_id != "ALL":
        route = store.get_route(route_id)
        if not route:
            raise ValueError(f"Route '{route_id}' does not exist.")
    name = sanitize_str(body.get("subscriber_name"), "subscriber_name", max_len=80, required=True)
    channel = sanitize_str(body.get("channel") or "EMAIL", "channel", max_len=12).upper()
    if channel not in VALID_CHANNELS:
        raise ValueError("Channel must be EMAIL or SMS.")
    contact = sanitize_str(body.get("contact"), "contact", max_len=120, required=True)
    if channel == "EMAIL" and not EMAIL_RE.match(contact):
        raise ValueError("Please enter a valid email address.")
    if channel == "SMS" and not PHONE_RE.match(contact):
        raise ValueError("Please enter a valid phone number (e.g. +1-555-0142).")
    min_severity = sanitize_str(body.get("min_severity") or "DELAY", "min_severity", max_len=20).upper()
    if min_severity not in VALID_ALERT_SEVERITIES:
        raise ValueError(f"Invalid minimum severity '{min_severity}'.")

    sub = {
        "subscription_id": short_id("SUB"),
        "route_id": route_id,
        "subscriber_name": name,
        "contact": contact,
        "channel": channel,
        "min_severity": min_severity,
        "active": True,
        "created_at": utc_now_iso(),
    }
    store.put_subscription(sub)

    route_label = f"Route {route['code']} ({route['name']})" if route else "All Metro City Routes"
    notifications = notifier.dispatch_event(
        event_type="SUBSCRIPTION_CONFIRMED",
        route_id=route_id,
        severity="INFO",
        subject=f"[RouteX] Alert Subscription Confirmed - {route_label}",
        message=f"Hi {name}, you are now subscribed to {min_severity}+ alerts for {route_label} via {channel}.",
        override_recipient=contact,
        override_channel=channel,
    )
    return jsonify(
        {
            "ok": True,
            "data": sub,
            "confirmation_notification": notifications[0] if notifications else None,
            "message": f"Subscribed {contact} to {route_label} alerts.",
        }
    ), 201


@app.route("/api/subscriptions/<subscription_id>", methods=["PUT"])
def api_update_subscription(subscription_id: str):
    existing = store.get_subscription(subscription_id)
    if not existing:
        return error_response(f"Subscription '{subscription_id}' not found.", status=404)
    body = parse_json_body()
    if "active" in body:
        existing["active"] = bool(body["active"])
    if "min_severity" in body:
        sev = sanitize_str(body["min_severity"], "min_severity", max_len=20, required=True).upper()
        if sev not in VALID_ALERT_SEVERITIES:
            raise ValueError(f"Invalid minimum severity '{sev}'.")
        existing["min_severity"] = sev
    store.put_subscription(existing)
    return jsonify({"ok": True, "data": existing, "message": "Subscription updated."})


@app.route("/api/subscriptions/<subscription_id>", methods=["DELETE"])
def api_delete_subscription(subscription_id: str):
    if not store.delete_subscription(subscription_id):
        return error_response(f"Subscription '{subscription_id}' not found.", status=404)
    return jsonify({"ok": True, "message": "Subscription removed."})


@app.route("/api/notifications", methods=["GET"])
def api_list_notifications():
    limit = sanitize_int(request.args.get("limit"), "limit", 1, 250, default=100)
    return jsonify({"ok": True, "data": store.list_notifications(limit=limit)})


@app.route("/api/demo/reset", methods=["POST"])
def api_reset_demo():
    if store.is_aws:
        return error_response("Demo data reset is disabled in AWS mode.", status=400)
    store.reset_demo_data()
    return jsonify({"ok": True, "message": "Local demo data reset to default Metro City dataset."})


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    debug = os.getenv("FLASK_DEBUG", "false").strip().lower() in {"1", "true", "yes"}
    logger.info("Starting RouteX on http://127.0.0.1:%d (%s)", port, store.mode_reason)
    app.run(host="0.0.0.0", port=port, debug=debug)
