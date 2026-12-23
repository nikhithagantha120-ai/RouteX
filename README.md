# RouteX — City Bus Route Tracking & Alert System

A scalable, cloud-ready full-stack web application built with **Python Flask**, **Boto3**, **Amazon DynamoDB**, **Amazon SNS**, **AWS IAM Roles (EC2 Instance Profiles)**, and **Amazon EC2**.

---

## 1. Project Overview

**RouteX** is a real-time city bus route tracking, live ETA estimation, fleet telemetry, and disruption alerting platform designed for both **commuters** and **transit operators/dispatchers**.

It runs seamlessly in two clearly separated modes:
- **AWS Cloud Mode:** Persists data in Amazon DynamoDB and broadcasts real-time service alerts via Amazon SNS, authenticating through Boto3's default credential chain (EC2 IAM Instance Profile).
- **Local Demo Mode:** Works completely offline without AWS credentials using thread-safe persistent JSON storage (`instance/demo_data.json`) and local Amazon SNS simulation with full delivery audit logging.

---

## 2. Problem Statement

**City Bus Route Tracking & Alert System: a scalable cloud**

Modern urban transit commuters struggle with unpredictable bus arrivals, unannounced detours, and overcrowded peak-hour coaches, while transit agencies need a scalable cloud control center to monitor fleet health, publish route advisories instantly, and notify affected riders reliably.

---

## 3. Key Features

- **Interactive Live Transit Map (`/`):** Stylized Metro City network map with shared transfer hubs, color-coded routes, line filtering, clickable stops with live ETAs, animated bus markers with status pulses, hover tooltips, and an auto-tracking simulation toggle.
- **Route Explorer & Live Timetables (`/routes`):** Search routes by line number, name, or stop; view ordered stop timelines with live ETA estimates, headways, fares, and active alert badges.
- **Live Fleet Tracker (`/fleet`):** Sortable/filterable vehicle telemetry (driver, speed, delay, occupancy, fuel/charge, GPS coordinates, direction) with inline updates. Updating a bus to **Breakdown** or **Delayed (≥10 min)** automatically creates a correlated alert and triggers an SNS notification.
- **Service Alerts & Commuter Reporting (`/alerts`):** Filter advisories by status, severity, and route; resolve/reopen/delete alerts; commuter-facing incident reporting form that alerts dispatch and subscribers.
- **Alert Subscriptions & SNS Audit Log (`/subscriptions`):** Subscribe via Email or SMS for specific routes (or network-wide) with minimum severity thresholds; pause/resume/delete subscriptions; inspect the full SNS notification log (`MessageId`, channel, recipient, timestamp, delivery status).
- **Operator Dispatch Console (`/admin`):** Full CRUD for bus routes and fleet vehicles, broadcast emergency/network-wide alerts via SNS, live AWS vs Local Demo diagnostics, and one-click demo data reset (in local demo mode only).

---

## 4. Technology Stack

| Layer | Technology |
|---|---|
| Backend | Python 3, Flask, Gunicorn |
| AWS SDK | Boto3 / Botocore (default credential chain) |
| Frontend | HTML5, CSS3, Vanilla JavaScript, Interactive SVG Transit Map |
| Database | Amazon DynamoDB (AWS Mode) / Atomic JSON Store in `instance/demo_data.json` (Local Demo Mode) |
| Notifications | Amazon SNS (AWS Mode) / Local SNS Simulation Log (Demo Mode) |
| Hosting | Amazon EC2 (`systemd` + Gunicorn) |
| Security / IAM | AWS IAM Roles & EC2 Instance Profiles (least privilege, zero hardcoded keys) |

---

## 5. Project Folder Structure

```text
routex/
├── app.py                     # Single-file Flask backend, REST API, DynamoDB & SNS integration
├── requirements.txt           # Python dependencies
├── README.md                  # Full project & AWS deployment guide
├── .gitignore
├── .env.example               # Non-secret environment variable template
├── deploy/
│   ├── iam-policy.json        # Least-privilege IAM policy for EC2 Instance Profile
│   ├── routex.service         # systemd service unit for EC2 deployment
│   └── setup_aws.sh           # AWS CLI script to create DynamoDB tables & SNS topic
├── templates/
│   ├── base.html              # Shared layout, sidebar navigation, modal & toast container
│   ├── index.html             # Live Transit Map & KPI overview
│   ├── routes.html            # Route explorer & stop ETA timelines
│   ├── fleet.html             # Live fleet tracker & telemetry updates
│   ├── alerts.html            # Service alerts & commuter incident reporting
│   ├── subscriptions.html     # Alert subscriptions & SNS delivery audit log
│   └── admin.html             # Operator dispatch CRUD console & AWS status
├── static/
│   ├── css/
│   │   └── style.css          # Responsive civic transit design system
│   ├── js/
│   │   └── script.js          # Map renderer, API client, CRUD & simulation controller
│   └── images/
│       └── routex-logo.svg    # RouteX brand emblem
└── instance/
    └── demo_data.json         # Persistent Metro City seed & runtime demo database
```

---

## 6. Application Architecture

```text
[Commuters / Operators Browser]
          │  HTTP / REST JSON
          ▼
[Amazon EC2 Instance — Gunicorn + Flask (app.py)]
   │  (IAM Instance Profile — zero hardcoded credentials)
   ├──► [Amazon DynamoDB]
   │       ├── routex_routes        (PK: route_id)
   │       ├── routex_buses         (PK: bus_id)
   │       ├── routex_alerts        (PK: alert_id, SK: created_at)
   │       ├── routex_subscriptions (PK: route_id, SK: subscription_id)
   │       └── routex_notifications (PK: notification_id, SK: sent_at)
   │
   └──► [Amazon SNS Topic: routex-transit-alerts]
           ├── Email / SMS / HTTPS subscribers
           └── Notification audit log persisted in routex_notifications
```

---

## 7. DynamoDB Table Design

| Table Name (env var) | Partition Key | Sort Key | Purpose |
|---|---|---|---|
| `routex_routes` (`DDB_ROUTES_TABLE`) | `route_id` (S) | — | Route metadata, line color, fare, headway, ordered stops with `(x, y, lat, lng, offset_mins)` |
| `routex_buses` (`DDB_BUSES_TABLE`) | `bus_id` (S) | — | Live bus telemetry, assigned route, driver, speed, delay, occupancy, coordinates |
| `routex_alerts` (`DDB_ALERTS_TABLE`) | `alert_id` (S) | `created_at` (S) | Service disruptions, detours, breakdowns, commuter reports, resolution timestamps |
| `routex_subscriptions` (`DDB_SUBSCRIPTIONS_TABLE`) | `route_id` (S) | `subscription_id` (S) | Rider alert subscriptions queried by route when events fire |
| `routex_notifications` (`DDB_NOTIFICATIONS_TABLE`) | `notification_id` (S) | `sent_at` (S) | Audit trail of every Amazon SNS publish / local simulated alert |

To provision all tables and the SNS topic automatically, run:

```bash
chmod +x deploy/setup_aws.sh
AWS_REGION=us-east-1 ./deploy/setup_aws.sh
```

---

## 8. IAM Role & Permission Requirements

RouteX **never** stores or requests `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY`. On EC2:

1. Open **IAM → Roles → Create role**.
2. Select **AWS service → EC2**.
3. Create and attach the least-privilege inline policy from [`deploy/iam-policy.json`](deploy/iam-policy.json) (replace `<ACCOUNT_ID>` and region if needed).
4. Name the role `RouteX-EC2-Instance-Role`.
5. Attach this role to your EC2 instance via **Actions → Security → Modify IAM role**.

---

## 9. SNS Topic Configuration

1. Create a standard Amazon SNS topic named `routex-transit-alerts` (handled automatically by `deploy/setup_aws.sh`).
2. Add Email/SMS/HTTPS subscriptions in the AWS Console as needed and confirm Email subscriptions.
3. Copy the Topic ARN into the `SNS_TOPIC_ARN` environment variable on EC2.

SNS notifications are published automatically for:
- **New Service Alert Created** (`ALERT_CREATED`)
- **Alert Resolved / Service Restored** (`ALERT_RESOLVED`)
- **Bus Breakdown or Major Delay (≥10m)** (`ALERT_CREATED` auto-generated from fleet update)
- **Commuter Incident Report** (`INCIDENT_REPORTED`)
- **Subscription Confirmation** (`SUBSCRIPTION_CONFIRMED`)

---

## 10. Local Installation Instructions

```bash
cd routex
python -m venv .venv

# Windows PowerShell
.\.venv\Scripts\Activate.ps1

# Linux / macOS
source .venv/bin/activate

pip install -r requirements.txt
```

---

## 11. Running the Application Locally

```bash
python app.py
```

Open **http://127.0.0.1:5000** in your browser.

If port `5000` is occupied, set another port:
```bash
# PowerShell
$env:PORT=5050; python app.py

# Linux / macOS
PORT=5050 python app.py
```

---

## 12. AWS EC2 Deployment Steps

1. Launch an **Amazon Linux 2023** (or Ubuntu 22.04+) EC2 instance (`t3.small` recommended).
2. Configure Security Group inbound rules:
   - `SSH (22)` from your IP
   - `HTTP (80)` / `Custom TCP (5000)` as needed (prefer Nginx reverse proxy on port 80/443 in production).
3. Attach `RouteX-EC2-Instance-Role` (EC2 Instance Profile).
4. Provision DynamoDB tables and SNS topic with `deploy/setup_aws.sh`.
5. Deploy code and install dependencies on EC2:
   ```bash
   sudo mkdir -p /opt/routex
   sudo chown ec2-user:ec2-user /opt/routex
   # Copy project files into /opt/routex
   cd /opt/routex
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
6. Install the `systemd` unit:
   ```bash
   sudo cp deploy/routex.service /etc/systemd/system/routex.service
   # Edit SNS_TOPIC_ARN and AWS_REGION inside the unit file
   sudo systemctl daemon-reload
   sudo systemctl enable --now routex
   sudo systemctl status routex
   ```
7. Verify health: `curl http://127.0.0.1:5000/api/system/status`.

---

## 13. Environment Variable Configuration

All environment variables are non-secret configuration (see `.env.example`):

| Variable | Default | Description |
|---|---|---|
| `ROUTEX_MODE` | `auto` | `auto` (use AWS if IAM creds & tables reachable, else demo), `demo`, or `aws` |
| `AWS_REGION` | `us-east-1` | AWS region for DynamoDB & SNS |
| `DDB_ROUTES_TABLE` | `routex_routes` | DynamoDB routes table name |
| `DDB_BUSES_TABLE` | `routex_buses` | DynamoDB buses table name |
| `DDB_ALERTS_TABLE` | `routex_alerts` | DynamoDB alerts table name |
| `DDB_SUBSCRIPTIONS_TABLE` | `routex_subscriptions` | DynamoDB subscriptions table name |
| `DDB_NOTIFICATIONS_TABLE` | `routex_notifications` | DynamoDB notifications table name |
| `SNS_TOPIC_ARN` | *(empty)* | Amazon SNS topic ARN (required for live SNS publish in AWS mode) |
| `PORT` | `5000` | HTTP bind port |
| `FLASK_DEBUG` | `false` | Enable Flask debug reloader (local dev only) |
| `DEMO_DATA_PATH` | `instance/demo_data.json` | Persistent JSON file for Local Demo Mode |

---

## 14. Testing Instructions

```bash
# 1. Health & mode check
curl http://127.0.0.1:5000/api/health
curl http://127.0.0.1:5000/api/system/status

# 2. Dashboard, routes, fleet, alerts, subscriptions
curl http://127.0.0.1:5000/api/dashboard
curl http://127.0.0.1:5000/api/routes
curl http://127.0.0.1:5000/api/buses
curl http://127.0.0.1:5000/api/alerts
curl http://127.0.0.1:5000/api/subscriptions

# 3. Advance fleet simulation tick
curl -X POST http://127.0.0.1:5000/api/buses/simulate
```

In the UI, verify:
- Live map renders all 6 routes, transfer hubs, and moving buses.
- Clicking **Advance Buses** / **Start Auto-Track** updates bus positions & stop ETAs.
- Creating/editing/deleting a route, bus, alert, or subscription persists across browser refresh and server restart.
- Updating a bus to **Breakdown** creates a `CRITICAL` alert and logs a simulated SNS notification.
