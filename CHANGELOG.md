# Changelog

## 1.5.4 — 2026-12-23

### Fixed
- Storm Mode's battery reserve could be undone by an automation or a Settings change to the
  same setting (e.g. a daily "on-grid cut-off 10%" rule), and Storm Mode stayed "active"
  while the battery discharged below the reserve.
  - A change from an automation, Settings or a raw register write to a setting the app is
    holding is now remembered as the value to restore later; the hold stays in effect until it
    ends (for the reserve, the higher value always wins).
  - Every minute the app re-checks held settings and puts them back if something outside the
    app (EG4 app or cloud, another tool) changed them, and re-applies Storm Mode's reserve to any
    inverter that is missing it.
  - Settings shows a note when a change is being held.

## 1.5.3 — 2026-12-22

### Changed
- Battery shows red while discharging: the battery power gauge arc and text tile turn red
  below −20 W, and battery power charts draw the part below zero (discharge) in red, with
  green kept for charging. The legend swatch shows both colours.

## 1.5.2 — 2026-12-22

### Fixed
- Setup → Cloud dongle list failed with "validation errors for DatalogListResponse … serverId"
  when the EG4 cloud sent an empty serverId. The list is now read directly and blank fields
  are tolerated.

### Changed
- Charging limits shows the battery temperature, the coldest and warmest cell, packs reporting
  and capacity separately, so you can compare them with the battery's own app.

## 1.5.1 — 2026-12-22

### Added
- Controls → **Charging limits**: for each inverter, what the battery is charging at and every
  limit that can cap it (battery BMS charge current, per-pack limits and cell temperature,
  inverter charge current reg 101, charge power % reg 64, AC charge power, charge SOC limit),
  with the one that matches the current rate highlighted.
- The same card lists everything the app is holding (charge boosts, reserve overrides) and who
  holds it, with a button to release all of it and restore the saved settings.

## 1.5.0 — 2026-12-22

### Added
- Storm Mode peak hours: set your utility's peak periods and only pre-charge from the grid
  outside them. The reserve still goes up right away; the grid charge pauses during peak and
  resumes after, unless the storm is due within a set number of hours.
- Storm Mode "Keep solar for the battery" (during peak hours, or whenever Storm Mode is on):
  evcc gets no spare solar until the battery reaches the pre-charge target, regardless of
  evcc's battery settings. The evcc probe and evcc grid-charge requests pause meanwhile.
- Storm page status shows the pre-charge state, peak hours and whether solar is being kept.

## 1.4.2 — 2026-12-19

### Fixed
- Battery state of charge is now **white everywhere**: the SOC gauge, the text tile and its bar, the
  SOC chart on the Overview, the device page and the Charts page. Green is kept for battery power,
  so the two no longer look alike. The colour is set in one place (`--soc` in `style.css`).

## 1.4.1 — 2026-12-19

### Fixed
- Grid in the Overview chart is now the same blue as the Grid tile, gauge and diagram.
- "Solar PV" is used everywhere (tiles, gauges, diagram, chart legends), matching the Overview chart.
- The diagram's "Home" and the "Home load" tile and gauge now say **Load**.

### Added
- **Setup → About** shows the app version (also on the Account page for non-admin users), with
  links to what's new, the project and issue reporting.
- A test checks that the version in the app, Dockerfile, changelog and Unraid template all match.

## 1.4.0 — 2026-12-18

### Added
- **Arrange everything on the Overview.** Every tile (Battery SOC, Solar, Battery, Grid, Home
  load, Generator), the power-flow diagram, Devices, GridBOSS smart ports, Quick actions and every
  chart is now a separate item that can go anywhere: a chart above the tiles, the diagram at the
  bottom, and so on. Press **Customize layout**, then:
  - drag items by ⠿ (mouse);
  - use ↑ ↓ or the position number (touch screens);
  - set panels and charts to ⅓, ½, ⅔ or full width, or **Tall** (two rows high), so smaller
    cards stack beside them;
  - remove items, add them back, or reset to the default.
- **Per-device layouts.** Choose **Layout: Just this device** in Customize to give a phone or wall
  tablet its own arrangement, saved in that browser. Viewer accounts can now arrange their own
  screen; they can't change the shared layout.
- The Battery SOC tile reads the **discharge cut-offs and charge limit from the inverters**
  (on-grid end-of-discharge SOC, off-grid/EPS low limit, system charge limit). "Time left" and
  "full in" now use your real settings: the off-grid cut-off while the grid is down, and the
  charge limit (for example "90% in 1h 20m") when it's below 100%. There's nothing to enter.

### Changed
- Layouts saved by earlier versions (charts only) are upgraded automatically: the standard tiles,
  diagram and cards are added in front of your charts.
- The phone-only reordering rules are gone; phones follow the layout (or their own).

## 1.3.0 — 2026-12-18

### Added
- **Arc gauges for the Overview's top tiles.** Choose plain text (as before) or text with arc
  gauges. Admins set the default under **Setup → Overview tiles**; each device can pick its
  own under **Overview → Customize** (handy for a wall tablet).
- Gauges are scaled to your system:
  - **Solar:** the array sizes from the solar forecast, capped by its AC limit.
  - **Battery:** the inverters' BMS current limits.
  - **Grid and home load:** your grid service size. The default is 200 A at 240 V = 48 kW.
  - **Generator:** an optional generator size.
- **Charge rate on the Battery SOC tile:** how fast the battery is filling or emptying in % per
  hour (for example +9.1%/h), and the time until full or until it reaches the level where
  discharging stops (for example "full in 3h 35m" or "20% in 6h 10m"). The battery size comes
  from the BMS (amp-hours × 51.2 V) or can be entered under Setup → Overview tiles, along with
  the discharge stop level (default 20%).

- The solar forecast widget shows the forecast location (for example "Austin, TX").

### Fixed
- Simulator: "kWh today" for solar showed only a third of the real value (only one of the
  three PV-string energy registers was filled).
- Added a test that loads all UI scripts together, to catch duplicate names that would stop
  the page from loading.

## 1.2.2 — 2026-12-16

### Fixed
- **"GitHub sign-in expired or was revoked" about once a day.** GitHub sign-ins from GitHub Apps
  (and, from January 2027, all new OAuth apps) expire after 8 hours. The app now saves the
  refresh token and renews the sign-in automatically. It refreshes only once even when several
  checks run at the same time, because GitHub refresh tokens can only be used once.
- A rejected GitHub sign-in no longer removes the unlock immediately. Lifetime supporters stay
  unlocked; monthly sponsors keep the normal 7-day grace period from the last successful check.
  Setup shows **Sign in again** instead of locking features.

## 1.2.1 — 2026-12-15

### Added
- **Two-factor sign-in for local accounts.**
  - Authenticator apps (TOTP): QR code or manual key; codes can't be reused.
  - Passkeys: Face ID, Touch ID, Windows Hello, phones, security keys.
  - 10 one-time recovery codes.
- **Sign in with a passkey** on the login page, with no password needed. The passkey's PIN or
  biometrics count as the second factor.
- **Sign-in security settings** for admins:
  - Require two-factor for nobody, admins or everyone, plus a per-user requirement.
  - Choose whether single sign-on users are also asked for two-factor here.
- Users who must use two-factor are walked through setup at their next sign-in. Until they
  finish, the session can only do two-factor setup.
- Admins can reset a user's two-factor. There's also a command-line reset:
  `python -m app.auth reset-mfa <user>`.
- Two-factor column in the Users list.

### Changed
- Sign-in, roles and security settings now sit in their own **Sign-in security** card under
  Setup. The Single sign-on card now holds only the provider settings.
- On desktop, the header stays on one row; the tab list scrolls instead of wrapping.
- Docker image is labelled with its version.

## 1.2.0

### Added
- Users with **viewer / operator / admin** roles, enforced on every API call.
- **Single sign-on** with OpenID Connect (Authentik, Keycloak, Authelia, Pocket ID, Zitadel,
  Entra ID, Google and others).
  - Authorization code flow with PKCE.
  - ID token checks: signature, issuer, audience, expiry, nonce.
  - Users can be created on first sign-in, with roles taken from groups.
  - Optional automatic redirect to the provider and single logout.
- Login page, account menu, change password, sign out on all devices.
- Break-glass recovery: `AUTH_DISABLED=1`, or `python -m app.auth reset-password <user>`.
- Inverter **Restart** (register 11 bit 7) and **Reconnect** for every device, under Controls.
- Prebuilt image at `ghcr.io/homelabengineer/eg4-local-control:latest`.

### Changed
- The old single web password is migrated to a user named `admin` with the same password.
- `/docs` and `/openapi.json` are admin-only once sign-in is on.
- Wrong-password lockout applies per username and address, so one person can't lock out a
  whole household behind a reverse proxy.
