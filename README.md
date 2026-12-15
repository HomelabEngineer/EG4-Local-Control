# EG4 Local Control

A self-hosted Docker container with a web UI. It replaces the EG4 Monitor portal for
FlexBOSS / GridBOSS systems (and other EG4 / Luxpower hybrids such as 18kPV, 12kPV, XP),
and it works over your LAN without Home Assistant.

* **Live monitoring:** a power-flow overview, data for each inverter, each battery module
  (SOC/SOH, cell voltage spread, cycles, firmware), the GridBOSS (L1/L2, UPS, generator,
  smart ports), and charts with daily energy.
* **Charge from the grid now:**
  * **Quick Charge**, the same function as the portal button. It sets holding register 233
    bit 0, plus a duration in register 234.
  * **AC Charge Boost.** It forces AC charge with a 00:00–23:59 window at the power and SOC
    you choose. Your original settings are saved to `/data/boost.json` and put back when
    you stop it, when the timer runs out, or after a crash or restart.
* **Every setting the portal exposes, read and written locally.** This covers AC charge,
  forced charge and forced discharge, EPS/backup, export and zero-export, peak shaving,
  green mode, SOC and voltage cut-offs, charge and discharge currents, and every
  `HOLD_*` / `FUNC_*` / `BIT_*` parameter that pylxpweb can name. They are grouped and
  searchable.
* **Schedules:** AC charge, PV-charge priority, forced discharge, AC first, peak shaving,
  generator and off-grid windows.
* **GridBOSS smart ports:** mode (Smart Load / AC Couple / Unused), enables, SOC and voltage
  thresholds, power shedding, time windows, and the generator registers.
* **Linked systems:** inverters are grouped by their parallel registers (107/108). The
  **Controls** page shows every inverter side by side with an **Apply to all** column.
  The charge buttons act on all inverters at once.
* **Raw register editor** for holding and input registers. Writes need a confirmation and
  are read back afterwards. There is also a one-click **settings backup** (a JSON dump of
  every holding register).
* **Firmware:** check for and start inverter and GridBOSS updates, follow progress, and list
  your dongles. See the limits below.
* Network scan, connection tester, optional web password, event log, and a built-in
  **simulator** so you can try everything without hardware.


## Free vs. supporter features

**Free, no key needed (monitoring):**
* the overview with power diagram, summary tiles and chart widgets;
* charts and daily energy;
* the solar production forecast;
* device, battery-module and GridBOSS live data;
* reading every setting, schedule and register, plus settings backups;
* history import, device setup, the log and the installable app.

**Supporter license (anything that changes equipment or acts on its own):**
* Quick Charge, AC Charge Boost and Quick Discharge;
* all inverter controls and settings, schedules and raw register writes;
* GridBOSS smart ports and generator start/stop;
* automations and alerts (webhook, SMTP, Gotify);
* Storm Mode;
* MQTT and evcc, including the excess-solar probe and battery modes;
* the API token;
* EG4 cloud firmware tools.

The server enforces this: locked API endpoints answer HTTP 402, and the automation, Storm
Mode, MQTT and evcc services don't run without a key. In the UI, locked pages show a
"supporter feature" card and settings pages become read-only.

**Unlocking.** Use either of these under **Setup → Supporter license**:

* **Sign in with GitHub.** Sponsor
  [@HomelabEngineer](https://github.com/sponsors/HomelabEngineer), then sign in from the
  app. GitHub's device flow shows a code you enter at github.com/login/device, and only
  `read:user` access is requested.
  * **$10+/month** unlocks while the sponsorship is active. It's re-checked twice a day,
    with a 7-day offline grace period.
  * **$100 one-time** unlocks for good.
* **License key.** Paste a key, e.g. a permanent key generated with
  `eg4-license-generator/generate-key.sh`. Keys are verified offline against the public key
  in `app/licensing.py`.

The GitHub check needs outbound access to `github.com`, `api.github.com` and
`raw.githubusercontent.com`. The maintainer setup, all on GitHub, is in
`eg4-license-generator/github-native/SETUP.md`.

If a license lapses, automations and MQTT stop. Storm Mode restores your normal settings.
Monitoring keeps working.

The key generator and license site live in the separate **eg4-license-generator**
project.
## MQTT

Turn this on under **MQTT/evcc**. It publishes one topic per value:

* `<prefix>/total/pv_power/state`
* `…/total/battery_power/state` (+ charge / − discharge)
* `…/total/grid_power/state` (+ import / − export)
* `…/total/load_power/state`
* `…/total/battery_state_of_charge/state`
* energy totals for today

There are also `inverter_N/…`, `gridboss_N/…`, `battery_N_M/…` and `evcc/…` topics, a JSON
copy of everything on `<prefix>/state`, and `<prefix>/status` online/offline (LWT). The
default prefix is `eg4local`. You can opt in to accept commands on `<prefix>/command`: the
JSON body is the same as `POST /api/group`.

## evcc

The **MQTT/evcc** page generates a ready-to-paste `evcc.yaml`, either for MQTT or for HTTP
with no broker. It defines grid, PV and battery meters, and `batterymode`:

* **1 – normal**
* **2 – hold:** raises the on-grid discharge cut-off to the current SOC.
* **3 – charge:** runs an AC charge boost.

The original settings come back when evcc returns to normal.

**Excess-solar probe.** When the batteries are full, the inverter throttles PV down to what
the house is using. That leaves evcc seeing a grid reading of about 0 W with no export, so
it never ramps the car up. The probe handles this:

* **When it probes:** SOC ≥ threshold, PV ≥ minimum, no meaningful grid import or battery
  discharge, and no real export already visible.
* **What it does:** reports a small fake export (default 600 W) on the evcc grid value only.
  evcc steps the charger up and the inverter un-throttles to cover it. This repeats until
  the PV ceiling is reached.
* **How it backs off:** the moment the extra load comes from the **grid or the battery**,
  the offset drops to 0 immediately. evcc then sees the real import and steps down. The
  probe waits a cooldown before trying again.

All thresholds are adjustable. For tight control, use a 5 s poll interval here and a 10–15 s
`interval` in evcc.

If the web UI has a password, generate an **API token**. evcc (or scripts) can then use
`?token=` or `Authorization: Bearer`.

## Automations & alerts

* **Conditions** are built from the current values: SOC, PV, grid, load, battery, grid
  outage, devices offline, temperatures, storm mode and so on. You can match all or any, set
  how long they must stay true, add a cooldown, and limit a rule to a time window.
* **Schedules** fire at a time of day on chosen weekdays.
* **Actions:** send an alert, change any setting (number, on/off function or schedule time)
  on one inverter or all of them, run a control (Quick Charge, Boost, Quick Discharge), call
  a webhook, or switch Storm Mode.
* **Clear actions** run when the conditions stop being true, e.g. restore a setting after the
  grid returns.

Templates are included for grid outage, low battery, device offline, an evening/morning
discharge cut-off, an outage reserve and a hot inverter. Messages can use `{soc}`, `{load}`,
`{grid}`, `{pv}`, `{rule}` and the other value names.

**Alert channels:** webhooks (default JSON, or a custom body template for Discord, ntfy,
Slack…), SMTP e-mail (STARTTLS, SSL or none) and Gotify. Each channel has a minimum level
and a Test button.

## Storm Mode

Enter your ZIP code. Active National Weather Service alerts for your location are checked
from api.weather.gov every 10 minutes (no API key needed). You choose which alert types
trigger it (tornado, severe thunderstorm, hurricane, winter storm, ice, high wind…). You can
also have it trigger on a thunderstorm forecast probability.

While Storm Mode is active:

* the on-grid discharge cut-off is raised to your **reserve SOC** on every inverter;
* if enabled, the batteries **pre-charge from the grid** to your target;
* alerts go out when it starts and ends.

It stays on for a hold period after the last alert ends, then restores everything. You can
also force it on or off, or leave it automatic. If an evcc "hold" also raises the same
cut-off, the higher value wins.

## History import from Solar Assistant

On the **Charts** page you can bring in the history Solar Assistant has recorded. Solar
Assistant keeps it in InfluxDB 1.x, in database `solar_assistant`, with measurements such
as "PV power", "Battery power", "Grid power", "Load power" and "Battery state of charge".
It uses a `combined` field, or per-inverter fields, which are summed.

**Option 1: direct import.** Solar Assistant's InfluxDB only listens on the Pi itself, so
open it to your network for the import:

```bash
ssh <user>@<sa-ip>
sudo su
nano /etc/influxdb/influxdb.conf
```

In the `[http]` section, change `bind-address` to:

```
bind-address = ":8086"
```

```bash
systemctl restart influxdb
```

Enter the Solar Assistant IP on the Charts page, pick the date range and press **Import**.

> **Undo it afterwards.** Once the import has finished, set
> `bind-address = "127.0.0.1:8086"` again and run `systemctl restart influxdb`. The
> database has no password, so it shouldn't stay open on your network.

**Option 2: CSV upload.** This doesn't need the port opened. Export on the Solar Assistant
Pi over SSH:

```bash
influx -database solar_assistant -format csv -precision s -execute 'SELECT mean(*) FROM "PV power","Battery power","Grid power","Load power","Battery state of charge" WHERE time > now() - 365d GROUP BY time(1m) fill(none)' > sa-history.csv
```

Then upload `sa-history.csv` on the Charts page. Any CSV with a time column plus
PV / battery / grid / load / SOC columns works too.

**About the imported data:**
* Daily kWh totals are rebuilt from the imported samples.
* Imported data never overwrites samples this app recorded itself.
* Solar Assistant reads the inverters only, so there is no GridBOSS data. Imported grid and
  load are the inverter-side values.

## Home load with a GridBOSS

The GridBOSS "load" CT only measures its non-backup load port, and in GridBOSS systems the
inverters' own grid registers aren't reliable. So whole-home load is calculated from the
energy balance on the GridBOSS grid CT:

**PV + battery discharge − battery charge + grid import + generator**

This matches what pylxpweb and eg4_web_monitor do. Today's import and export come from the
GridBOSS counters.

## Solar production forecast

Set this up from the **⚙** on the "PV today" chart. Enter your ZIP code (or the Storm Mode
ZIP is used), then each array's DC size, tilt and compass azimuth (90 = east, 180 = south,
270 = west).

* **Weather source:** Open-Meteo hourly irradiance on each array's own plane (free, no key),
  refreshed every 30 minutes.
* **What's modelled:** performance ratio, cell temperature and an optional inverter clipping
  limit.
* **Shown on the card:** yesterday's actual production, generated vs remaining today, and
  tomorrow's forecast. The chart shows predicted vs actual, a "now" marker, cloud cover and
  sky icons.
* **Auto-calibration** learns from your own history. It uses the 90th percentile of
  actual ÷ predicted over 3 weeks, so curtailed full-battery days don't drag it down.
* **Use elsewhere:** the forecast values are available to automations
  (`forecast_tomorrow_kwh`…) and on MQTT (`total/pv_forecast_*`). For example, "if tomorrow
  < 15 kWh, grid-charge overnight".

## Overview charts

The Overview has a chart area. Press **Customize** to add, remove,
reorder or resize charts:

* PV forecast
* power overview (load / grid / PV)
* battery power
* SOC
* PV
* grid
* load
* daily energy bars

Each chart has its own time range (6 h to 30 days) and a hover read-out. The layout is
saved on the server, so every browser sees the same overview.

## Generator (GridBOSS)

**Overview.** A **Generator** tile and a flow-diagram node appear whenever the generator is
supplying power (more than 20 W on the GridBOSS generator port).

**Controls → GridBOSS generator** shows:
* running state, power per leg, voltage and frequency;
* the GridBOSS warm-up, cool-down and auto turn-off settings;
* **Start / Stop** buttons. These write the GridBOSS remote generator control
  (`MIDBOX_HOLD_GEN_REMOTE_CTRL`, register 225): 1 = start, 0 = stop.

The generator must be wired to the GridBOSS start contacts with remote/auto start enabled.

**Automations** can start or stop it too: use target "GridBOSS". There are templates for
"Outage: start generator below 30%" and "stop at 85% or when the grid returns".

## Restart & reconnect

Under **Controls → Restart & reconnect**:

* **Restart** (inverters only) does the same as "Restart inverter" in the EG4 portal. It writes
  holding register 11 bit 7 (`ResetSetting.InvReboot`) and nothing else, because the register's
  other bits are reset commands. The inverter's outputs can drop briefly while it restarts. In a
  parallel system, restart one unit at a time. If the grid is down, the app asks a second time
  before sending the restart.
* **Reconnect** (any device) drops and re-opens this app's link to that device or dongle. It
  doesn't touch the hardware.

The GridBOSS and the Wi-Fi dongles have no documented remote reboot. If Reconnect doesn't help,
power-cycle them by hand.

## Fast Zero Export

**Controls** has a **Fast Zero Export** toggle (register 110 bit 1, `FUNC_RUN_WITHOUT_GRID`).
It is the same button as on the EG4 portal's Grid Sell tab. It speeds up the zero-export
loop so the system doesn't back-feed. Use it with **Export to grid** off, and apply it to
all inverters in a parallel system.

## Install as an app (PWA)

The UI is an installable Progressive Web App, with a manifest, icons, a service worker and
shortcuts. Open it in Chrome, Edge or Safari and use the browser's own **Install app** /
**Add to Home Screen**.

Browsers only allow installing (and service workers) on **HTTPS**, or on `http://localhost`.
So open it through your reverse proxy with a valid certificate, not `http://<ip>:8080`.

After an update, every asset URL carries a content hash (`?v=…`), so browsers, reverse proxies and the installed app always load the new UI. The app shell loads offline, but live data always comes from the server; `/api` is never
cached. On phones, navigation is a bottom tab bar (Overview, Controls, Charts, Devices,
More) with a sheet for the other pages.

## Forcing the phone or desktop layout (kiosks, tablets)

The layout is picked by screen width: phone layout at 760 CSS px or less. To override it on
one device:

* add `?view=mobile` to the URL, e.g. `https://eg4.example.com/?view=mobile#/overview`;
* or use **Setup → General → Layout on this device**.

The choice is remembered on that device. `?view=mobile&vw=700` sets the phone-layout width
(320–760; the default is 600). `?view=desktop` forces the desktop layout, and `?view=auto`
goes back to automatic. This works in Fully Kiosk Browser and in the installed app.

## Connecting to your equipment (all local)

| Connection | When to use it |
|---|---|
| **EG4 dongle (TCP 8000)** | The stock WiFi/Ethernet dongle on each inverter and on the GridBOSS. Dongles on **V3.x firmware (label "E-WiFi ENC")** encrypt this port. The container handles that by negotiating the dongle's TLS-PSK channel automatically, using pylxpweb ≥ 0.10 on Python 3.13. You need the **dongle serial** and the **device serial**. |
| **Modbus TCP** | An RS485-to-Ethernet adapter (for example a Waveshare) wired to the inverter's RS485/INV port, set to 19200 8N1 in Modbus TCP server mode. This is the most robust option, and it keeps working whatever EG4 does to dongle firmware. |
| **USB-RS485** | An adapter passed into the container (`devices:` in compose). |

Add one entry per physical device: each FlexBOSS, plus the GridBOSS. Leave **Kind = auto**.

> **One client per dongle.** A dongle serves only one local client reliably. If other
> monitoring software is connected to the same dongle, disconnect it or give one of them a
> separate RS485 link. Mismatched or garbled readings are the usual sign that two clients
> share a dongle.

## Install

### Recommended: prebuilt image

A prebuilt image is published on GitHub Container Registry:

```bash
docker pull ghcr.io/homelabengineer/eg4-local-control:latest
```

**Docker Compose** (the included `docker-compose.yml` already uses this image):

```bash
docker compose pull
docker compose up -d
# open http://<server>:8080  →  Setup → Add device  (or tick "Simulator" to explore first)
```

**Plain Docker:**

```bash
docker run -d --name eg4-local --restart unless-stopped --network host \
  -e TZ=America/New_York \
  -v /mnt/user/appdata/eg4-local:/data \
  ghcr.io/homelabengineer/eg4-local-control:latest
```

**Unraid:** add `unraid-template.xml` as a user template. It points at the prebuilt image.

**Updating:** run `docker compose pull && docker compose up -d` (or pull the image again and
recreate the container). Your settings and history in `/data` are kept.

### Building it yourself

Build from source only if you're changing the code:

```bash
docker compose up -d --build
# or
docker build -t eg4-local-control .
```

When building, uncomment `build: .` in `docker-compose.yml`.

Configuration, history (SQLite) and boost state are kept in `/data`. The EG4 cloud password
and the web password are stored in `/data/config.json` with mode 600.

## Honest limits

* **Firmware images are only available from EG4's cloud.** EG4 doesn't publish firmware
  files. The portal's "Remote Update" asks EG4's servers to push the image through the
  dongle. So inverter and GridBOSS updates need an EG4 account (Setup → Cloud). This
  container triggers the update, shows the eligibility check and tracks progress, but the
  bytes come from EG4. Multi-step updates need **Start** pressed again after each step,
  just like in the portal.
* **Dongle firmware has no API at all.** EG4 updates dongles from the EG4 Monitor app
  (Dongle Connect, over the dongle's own WiFi or Bluetooth) or from the dongle's local page
  on V3+ firmware. The container lists your dongles and their online status, but it can't
  flash them.
* **Storm Mode and the solar forecast** need internet access from the container to api.weather.gov, api.open-meteo.com and api.zippopotam.us (ZIP lookup — entering latitude/longitude removes that one).
* **Quick Discharge** has no known local register, so it goes through the cloud. Forced
  discharge works locally.
* **Clock/DST sync** is not implemented. The register layout varies by model; use the raw
  editor if you need it.
* **Scaling is confirmed only where it was verified.** Settings marked **raw** are written
  exactly as you type them, with a hint about the likely unit. Confirmed values (kW, V, %, A)
  are converted for you.
* **Untested against real FlexBOSS/GridBOSS hardware by me.** It was built and tested
  against the bundled Modbus simulator, with the register maps from
  [pylxpweb](https://github.com/joyfulhouse/pylxpweb) (live-verified on FlexBOSS21, 18kPV
  and GridBOSS). Take a **Backup settings** snapshot before experimenting.

## Credits

* [pylxpweb](https://github.com/joyfulhouse/pylxpweb) (MIT) handles transports, register
  maps, TLS-PSK dongle support and the cloud API.
* The GridBOSS smart-port register layout is ported from
  [eg4_web_monitor](https://github.com/joyfulhouse/eg4_web_monitor) (MIT).
* [lxp-bridge](https://github.com/celsworth/lxp-bridge) documents the dongle protocol.

## API

Everything the UI does is available at `/api/*`, and FastAPI docs are at `/docs`. Examples:

```bash
# quick charge every inverter for 60 minutes
curl -X POST http://host:8080/api/group -H 'Content-Type: application/json' \
  -d '{"op":"action","action":"quick_charge_start","minutes":60}'
# set AC charge power to 8 kW on all inverters (register 66, kW)
curl -X POST http://host:8080/api/group -H 'Content-Type: application/json' \
  -d '{"op":"set","type":"value","addr":66,"value":8}'
```
