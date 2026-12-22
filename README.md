# EG4 Local Control

![EG4 Local Control overview: gauge tiles with battery charge rate, live power flow, GridBOSS smart ports and the solar forecast for a 17.2 kW system in Austin, TX](docs/screenshot.png)

![Storm Mode active for a Severe Thunderstorm Watch in Austin, TX, pre-charging off-peak](docs/storm.png)

![MQTT and evcc settings with the excess-solar probe running](docs/evcc-mqtt.png)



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
* **Users and roles** (viewer, operator, admin) with optional **single sign-on** through
  Authentik, Keycloak, Authelia or any other OpenID Connect provider, and **two-factor
  sign-in** with an authenticator app or passkeys.
* Network scan, connection tester, event log, and a built-in **simulator** so you can try
  everything without hardware.


## Free vs. supporter features

**Free, no key needed (monitoring):**
* the overview with power diagram, summary tiles and chart widgets;
* charts and daily energy;
* the solar production forecast;
* device, battery-module and GridBOSS live data;
* reading every setting, schedule and register, plus settings backups;
* history import, device setup, the log and the installable app;
* local accounts (MFA - passkey and TOTP);
* OIDC SSO.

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

If sign-in is turned on, generate an **API token**. evcc (or scripts) can then use
`?token=` or `Authorization: Bearer`. The token gets the role set under Setup → Single sign-on →
API token role. evcc needs **Operator** to switch the battery mode.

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

### Charging slower than expected?

Controls → **Charging limits** shows, for each inverter, every limit that can cap battery
charging and highlights the one that matches the current rate. With zero export on, the
inverters reduce solar to whatever the battery and loads can take, so a battery limit looks
like "solar stuck". Common causes are cold batteries (the BMS cuts charge current), a full
battery tapering, or the inverter's charge current setting. The card also lists anything this
app is holding (charge boosts, reserve changes) and can release all of it.

### Peak hours (time-of-use)

Add your utility's peak periods (days plus start and end time, in the server's local time;
overnight periods like 22:00–06:00 work).

* **Only charge from the grid outside peak hours**: the reserve is still raised right away,
  but the grid pre-charge pauses while a peak period is on and resumes when it ends. If the
  storm is due within the hours you set (default 2), it charges during peak anyway; set 0
  to never charge during peak.
* **Keep solar for the battery** (*During peak hours* or *Whenever Storm Mode is on*): the
  battery fills from solar before the car. evcc is sent no export and no battery charging,
  and while the battery can take more it sees a small grid import (up to 1 kW), so it steps
  solar charging down and stops, whatever its own battery settings are. The "try out" probe
  is paused, and an evcc "charge from grid" request waits too. This ends when the battery
  reaches the pre-charge target, and evcc then gets the excess again. evcc's own grid-import
  statistics include that small reported import during these times.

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

## Overview tiles: text or gauges

The tiles at the top of the Overview (battery, solar, grid, home load, generator) can show plain
numbers or **arc gauges**. Pick the default for everyone under **Setup → Overview tiles**, or for
just one device (such as a wall tablet) under **Overview → Customize → Top tiles on this device**.

The gauges are scaled to your system:

| Gauge | Full scale |
|---|---|
| Solar | Total array size from the solar forecast settings, capped by its AC limit. Until you enter it, about 10 kW per inverter. |
| Battery | The inverters' BMS charge/discharge current limits × battery voltage. |
| Grid, Home load | Your grid service size: amps × voltage. Default 200 A at 240 V = 48 kW. |
| Generator | Generator size, if you enter one. |

The **Battery SOC** tile also shows how fast the battery is filling or emptying in % per hour,
and the time until it's full or reaches the level where discharging stops. Both are worked out
from the battery power and the battery size:

* **Battery size** is read from the BMS (amp-hours × 51.2 V). Enter it under Setup → Overview
  tiles if that's wrong, for example if your inverters share one battery bank and it gets counted
  twice.
* **The limits** come from your inverters every 10 minutes, so there's nothing to enter:
  * discharging stops at the on-grid end-of-discharge SOC, or the off-grid (EPS) cut-off while
    the grid is down;
  * charging stops at the system charge limit, shown as for example "90% in 1h 20m".

### Arranging the Overview

Everything on the Overview is a separate item you can move: each tile, the power-flow diagram,
Devices, GridBOSS smart ports, Quick actions and every chart. Press **Customize layout**, then:

* **Move:** drag an item by ⠿ with a mouse, or use ↑ ↓ and the position number (works on touch
  screens).
* **Size:** set panels and charts to ⅓, ½, ⅔ or full width, and tick **Tall** to make one two
  rows high so smaller cards stack beside it. Tiles next to each other share their row evenly.
* **Add and remove:** remove anything, add it back (charts can be added more than once), or reset
  to the default.
* **Layout: Shared with everyone / Just this device.** Give a phone or wall tablet its own
  arrangement, saved in that browser. Viewer accounts always use "Just this device".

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

## Users, roles and single sign-on

Until you create an account, anyone who can reach the app has full control, as before. Under
**Setup → Users & sign-in**, create an admin account: from then on everyone has to sign in.
Each user has one of three roles:

| Role | Can |
|---|---|
| **Viewer** | See everything: overview, charts, devices, settings, log. Changes nothing. |
| **Operator** | Also use the controls: grid charging, inverter settings and schedules, GridBOSS ports and generator, restart/reconnect, Storm Mode, automations. |
| **Admin** | Everything, including Setup, users, sign-in settings, devices, firmware, MQTT/evcc, data import, raw register writes and the license. |

The server enforces roles on every API call; the UI also hides what an account can't use. A
viewer account suits a wall tablet or kiosk.

Other details:

* Sessions last 30 days by default and renew while in use. Changing a password, disabling a
  user or **Sign out on all devices** ends that user's other sessions right away.
* Five wrong passwords for one username from one address lock that pair for 10 minutes.
  Other users aren't affected, even behind a shared reverse proxy.
* If you used the old single web password (or `WEB_PASSWORD`), it becomes a user named
  `admin` with the same password the first time the new version starts.

### Single sign-on (OpenID Connect)

Works with Authentik, Keycloak, Authelia, Pocket ID, Zitadel, Entra ID, Google and other
standard OpenID Connect providers. It uses the authorization code flow with PKCE, and the ID
token's signature, issuer, audience, expiry and nonce are all checked.

**Authentik example:**

1. In Authentik, go to **Applications → Providers → Create → OAuth2/OpenID Provider**:
   * **Client type:** Confidential.
   * **Redirect URIs:** Strict, and the URI shown under Setup → Single sign-on in this app,
     for example `https://eg4.example.com/auth/oidc/callback`.
   * **Signing key:** pick one (for example the authentik self-signed certificate), so ID
     tokens are signed with RS256. If you leave it empty, Authentik signs with the client
     secret (HS256). That also works here, but a signing key is the better setup.
2. Create an **Application** linked to that provider. Note its slug, plus the provider's
   Client ID and Client Secret.
3. Optional: create groups such as `eg4-admins` and `eg4-operators` and add people to them.
   Authentik sends group names in the `groups` claim with the default `profile` scope.
4. In this app, open **Setup → Single sign-on**, turn it on and fill in:
   * **Issuer URL:** `https://auth.example.com/application/o/<application-slug>/`
   * **Client ID** and **Client secret** from step 2.
   * **Admin groups / Operator groups:** for example `eg4-admins` and `eg4-operators`.
5. Press **Test connection**, then **Save sign-in settings**. The login page now shows
   **Sign in with Authentik**.

Options:

* **Create users on first sign-in.** New people get a role from their groups. Anyone not in
  a listed group gets the **default role**. Set the default to *Refuse sign-in* to allow only
  the listed groups.
* **Update roles from groups at every sign-in** keeps roles in step with your provider.
* **Link to an existing user with the same verified e-mail** attaches SSO to an account you
  created by hand. This only applies when the provider marks the e-mail as verified.
* **Skip the login page and go straight to Authentik.** Opening the app sends you directly to
  the provider. Use `/login?local=1` to reach the password form.
* **Allow username + password sign-in** can be turned off once SSO works. The app only lets
  you do this while you're signed in through SSO, so you can't lock yourself out by accident.
* **Signing out here also signs out of Authentik** ends the provider session too (single
  logout).
* **Public URL of this app.** Set this if the redirect URI shown is wrong, for example behind
  a reverse proxy that doesn't pass `X-Forwarded-Proto` and `X-Forwarded-Host`.

### Two-factor sign-in (authenticator app and passkeys)

Each local user can add a second step under the account badge (top right) → **Two-factor
sign-in**:

* **Authenticator app.** Scan the QR code with Google Authenticator, Microsoft
  Authenticator, Authy, 1Password, Bitwarden or similar, or type the key in by hand. Then
  enter the 6-digit code to turn it on. Each code works only once.
* **Passkeys.** Face ID, Touch ID, Windows Hello, a phone or a security key. A passkey can
  be the second step after a password, and it also adds a **Sign in with a passkey** button to
  the login page, so no password is needed. Passkeys need the app opened over **HTTPS with a
  host name** (for example `https://eg4.example.com` through your reverse proxy). This is a
  browser rule, so they can't be used on a plain `http://192.168.x.x` address.
* **Recovery codes.** Turning on the first method shows 10 one-time codes to save. Each one
  replaces the second step once if you lose your phone or passkey. You can get a new set any
  time.

Admins set the rules under **Setup → Sign-in security**:

* **Require two-factor for password sign-in:** no, admins only, or everyone. You can also
  require it for single users under Users → Edit.
* People who must use two-factor and haven't set it up are walked through it right after
  their password at the next sign-in. Until they finish, they can't do anything else.
* **Also ask single sign-on users for two-factor here** is off by default, because
  Authentik (or your other provider) usually handles two-factor itself. Turn it on to ask
  SSO users for their authenticator app or passkey here as well.
* Lost phone: Users → Edit → **Reset two-factor** removes their app, passkeys and recovery
  codes and signs them out.
* API tokens (evcc, scripts) skip two-factor. Keep the token secret and give it the lowest
  role that works.

Five wrong codes end the sign-in attempt. Authenticator secrets and passkey public keys are
stored in `/data/users.json` (mode 600), and recovery codes only as hashes.

### Locked out?

* Reset or create an admin password from the server:
  `docker exec -it eg4-local python -m app.auth reset-password admin`
  The app picks up the change immediately.
* Lost your authenticator and recovery codes:
  `docker exec -it eg4-local python -m app.auth reset-mfa admin`
* Or start the container once with `AUTH_DISABLED=1`. This switches sign-in off completely,
  and the UI shows a red "sign-in bypassed" badge. Fix the problem, then remove the variable.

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

**Unraid:** install **EG4 Local Control** from the **Apps** tab (Community Applications). The
template lives in [eg4-local-control-unraid-ca](https://github.com/HomelabEngineer/eg4-local-control-unraid-ca);
`unraid-template.xml` here is a copy for manual installs.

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
and the single sign-on client secret are stored in `/data/config.json`, and users (with
scrypt-hashed passwords) in `/data/users.json`, both with mode 600.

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

Everything the UI does is available at `/api/*`, and FastAPI docs are at `/docs` (admins only once
sign-in is on). With sign-in on, add `-H "Authorization: Bearer <API token>"` to these. Examples:

```bash
# quick charge every inverter for 60 minutes
curl -X POST http://host:8080/api/group -H 'Content-Type: application/json' \
  -d '{"op":"action","action":"quick_charge_start","minutes":60}'
# set AC charge power to 8 kW on all inverters (register 66, kW)
curl -X POST http://host:8080/api/group -H 'Content-Type: application/json' \
  -d '{"op":"set","type":"value","addr":66,"value":8}'
```

## Releasing a new version

The version shown under Setup → About comes from `app/__init__.py`. For each release, set the
same number in all four places. The tests fail if any of them disagree:

1. `app/__init__.py`: `__version__ = "x.y.z"`
2. `Dockerfile`: `ARG VERSION=x.y.z`
3. `CHANGELOG.md`: a new `## x.y.z` section at the top
4. `unraid-template.xml` (and the CA repo's copy): a new `### x.y.z` entry at the top of `<Changes>`

Then tag the commit `vx.y.z` and push the image.
