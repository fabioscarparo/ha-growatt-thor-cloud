# Changelog

## 0.15.0
### New
- The messages of refused or failed actions are translated, in English and Italian. The reason
  given by Growatt's cloud stays as it is.
- *CT or meter* diagnostic binary sensor: whether the charger has a CT or meter connected to
  measure the grid.
- Wallbox card: one grid sensor for both directions, such as the charger's *Grid power*, works
  as *Grid import* if it is negative while exporting, or as *Grid export* if it is negative
  while importing. With one sensor, the grid circle shows the direction the power is going in.

### Changed
- The debug log masks the account name and the user id, in requests too.
- The manifest declares the EV charging category.

### Fixed
- Wallbox card:
  - a failed action no longer shows a second message in English over Home Assistant's own;
  - the booking dialog shows the reason in the user's language, and fits all the limit types
    on phones 320 px wide.

## 0.14.1
### Fixed
- *General - Clock from Home Assistant* and the *Fast - Limit*, *Fast - Start* and *Boost - Type*
  choices went back to their defaults when Home Assistant restarted, or the integration was
  reloaded, during a cloud outage.
- With a polling interval of 5 minutes or more, a single failed poll made every entity
  unavailable. The last values now last until a second poll in a row fails.
- A login refused once while the integration runs no longer stops polling to ask for the
  password: it is tried again after the usual 5 minute pause, and only a second refusal in a
  row asks for it.
- *Grid power* appears as soon as a CT is connected, without reloading the integration.
- Wallbox card:
  - narrow cards no longer cut the energy flow, the buttons and the badges: the circles get
    smaller below 300 px and leave room for the sentence below them under 220 px;
  - the charge mode stays readable while a session locks it;
  - times follow the 12 or 24 hour format of the user's profile;
  - the booking dialog opens with the keyboard on the chosen start, and shows the whole
    message of a failed action on small screens.

## 0.14.0
### New
- A warning in *Settings > Repairs* while a charger without a CT or meter is in PV Linkage, in
  which it does not charge: choose Fast or Off-peak.

### Changed
- A CT counts as connected only when the charger reports one (`ct` in `/ocpp/charge/info`):
  the grid sampling setting reads CT 2000:1 by default, also with nothing connected. Without a
  CT or meter, *Grid power* is neither created nor read (the entity left from 0.13 shows as no
  longer provided and can be deleted), and *Charge mode* no longer offers PV Linkage.

## 0.13.2
### Fixed
- *Power* on three-phase chargers showed the power of one phase, a third of the real value:
  Growatt reports the voltage and current of one phase only. The power is now voltage x
  current x the phases in use, shown in the new `phases` attribute and measured from the
  session energy after a few minutes of charging, so a single-phase car on a three-phase
  charger reads right too. Until then the phases are the last session's, else 3 on chargers
  rated above 7.4 kW.

## 0.13.1
### Changed
- *Grid power* keeps its last reading across 1-2 brief `/ocpp/meterInfo` errors instead of
  dropping to unknown right away, and backs off only after 3 consecutive failures (every 5
  minutes if it has worked before, every 6 hours if it has never answered).
- Disabling *Grid power* in Home Assistant stops polling `/ocpp/meterInfo`.
- Documented the sign of *Grid power* (positive = importing from the grid, negative = exporting).
- Simplified staged plan alignment by removing the internal sync cache.

## 0.13.0
### New
- *Grid power* (sensor, W): power measured at the grid connection by the charger's CT or meter,
  on chargers that have one. If Growatt does not report it, the integration retries every 5
  minutes instead of on every poll.

### Changed
- Fewer requests to Growatt's cloud: the charger list is read every 5 minutes with the settings,
  and scheduled starts are polled every minute only when entering or leaving a reserved state,
  around a scheduled start time, or right after a change.
- *Energy charged today* resets right at local midnight instead of waiting for the next poll.
- Renaming a charger or updating its firmware updates the device in Home Assistant without
  reloading the integration.
- The staged schedule and Boost values align once per update instead of once per entity, and any
  `password` field returned by `configInfo` is dropped with the other credentials.

## 0.12.0
### New
- *Firmware* (update entity): the firmware the charger runs and the newest one Growatt offers,
  checked every few hours. Read-only: it cannot install.
- *General - Load balancing all-day limit* also works on chargers without time slots (set to a
  country other than Italy), where it writes the charger's limit setting itself.

### Fixed
- A setting written from Home Assistant no longer shows the old value again for a moment
  before the charger confirms it.
- *Last charge* also updates on chargers that record a session only once the car is unplugged.
- Chargers shared with your account: no clock warning and no attempt to change their clock.
- Re-authentication no longer fails while the account's charger list is momentarily empty, and
  the login never sends an expired token.
- Values the charger would reject are refused before sending: impossible daylight saving dates,
  a duration limit over 23 h 59 min, a manual Boost that starts and ends at the same time, manual
  Boost in Off-peak, more than 5 Off-peak slots, load balancing in PV Linkage.
- A charger removed from the account turns its entities unavailable without errors.
- Wallbox card: times follow Home Assistant's time zone, buttons wait for a command instead of
  sending it twice, arrow keys work in the booking dialog, and the cost shows the charger's
  currency.

## 0.11.1
### Changed
- hacs.json: no `render_readme`, which HACS no longer reads.

## 0.11.0
### New
- Wallbox card: in Fast, outside a session, *Scheduled start* opens a dialog to start
  charging now or at a time (once or every day), with an energy, cost or duration limit.
  With a scheduled start it opens on that one, and saving replaces it.
- *General - All-day tariff* (number): the price per kWh for the whole day, which Growatt
  uses for the session cost, written as a single slot. Setting it replaces any time slots;
  it shows unknown while there are some.
- Action `growatt_thor_cloud.set_tariff`: replaces the tariff with up to 6 time slots, each
  with its price. Slots that overlap, or that start and end at the same time, are refused
  before anything is sent.
- *Tariff* sensor: the time slots of the tariff (from, to, price) in the `slots` attribute.

## 0.10.1
### Changed
- Icons for *General - Time zone*, *General - Daylight saving start* and *end*, and
  *General - Clock from Home Assistant*.

## 0.10.0
### New
- *General - Clock from Home Assistant* (switch, off by default): keeps the charger's time
  zone and daylight saving period on Home Assistant's clock. Turning it on sets them right
  away; while it is on, the daylight saving dates move to the next period once one is over.
- *General - Time zone* (select), *General - Daylight saving start* and *end* (text,
  `MM-DD`): the charger's clock, set by hand. Unavailable while the switch above is on.
- The Repairs warning about the charger's clock has a *Fix* button: it shows the time zone
  and daylight saving period of Home Assistant and sets them on the charger once.

## 0.9.1
### Fixed
- *Fast - Start*, *Fast - Start at* and the *Fast - Limit* entities show the next scheduled
  start, also one made outside Home Assistant: with a start at 22:00 set elsewhere they showed
  "now" and an unknown time. Values staged in Home Assistant stay until another scheduled
  start appears.

## 0.9.0
### New
- *Load balancing limit* (sensor, kW): the household limit that load balancing applies,
  available while it is on, with the time slots of its schedule (days, from, to, kW) in the
  `slots` attribute.
- *General - Load balancing all-day limit* (number, kW): one limit for the whole day, written
  as a single all-day slot. Setting it replaces any time slots; it shows unknown while there
  are some.
- Action `growatt_thor_cloud.set_load_balancing`: replaces the load balancing schedule with up
  to 10 time slots, each with its days and limit, and turns load balancing on. Slots that
  overlap, or that start and end at the same time, are refused before anything is sent.

## 0.8.3
### Changed
- New integration icon in Home Assistant: the wallbox in white on Home Assistant blue.
- README: a new title graphic under the icon, with a variant for dark mode.

## 0.8.2
### Changed
- *Wallbox card*: no longer marked as beta.
- README: the card images show the home battery; *Charge modes* explains that a charging home
  battery takes the PV Linkage surplus first; a new *Energy dashboard* section shows how to
  add *Energy charged today* and get monthly totals.

### Fixed
- *Wallbox card*: the help (?) button in the card editor opens the card's section of the
  README again; it pointed to the section's former title.

## 0.8.1
### Fixed
- *Energy charged today*: a session open at midnight was counted twice, on the day before
  with the energy charged until midnight and again in full on the day it ended. The sensor
  now counts the energy charged since local midnight; the part of an open session already
  counted on the day before is kept across restarts. Statistics recorded before this version
  are not corrected.
- *Wallbox card*: the links to the home battery are redrawn when Home Assistant puts the card
  back on the page; they could stay where the circles were at a different card width.
- *Wallbox card*: clearer help text for *Grid export* in the card editor.

## 0.8.0
### New
- *Energy charged today* (sensor, kWh, `state_class: total`): energy of the sessions that
  ended today plus the session in progress. A session is counted on the day it ends; the
  value resets at local midnight (`last_reset`).
- *Wallbox card*: home battery support with the `battery_power`, `battery_charging_positive`
  and `battery_soc` options. The battery is drawn below the wallbox with its state of charge
  and power, linked to solar while it charges from solar and to the wallbox while it supplies
  the car.
- *Wallbox card*: `grid_export_power` option.

### Changed
- *Wallbox card*: with `grid_export_power` set, the PV Linkage surplus is the power exported
  to the grid, which is the value the charger reads from the meter, so a charging home battery
  lowers it. Without it, the surplus is estimated as solar production minus the home
  consumption (wallbox excluded) and the battery charging power.
- *Wallbox card*: while charging, the charging power is split between solar, battery and grid.
  The rest of the home is supplied first, from solar, then the battery, then the grid; the
  wallbox gets what is left.

## 0.7.2
### Fixed
- *Wallbox card*: Home Assistant now finds the card also when it loads before the dashboard.
  It showed "Custom element doesn't exist: thor-wallbox-card" and was missing from *Add card*.

## 0.7.1
### Changed
- *Wallbox card*: while power flows, a dot runs along the line from solar or grid towards
  the wallbox, faster as the power grows.
- *Wallbox card*: more spacing around the content, and rounder fault, unreachable and RFID
  boxes.

### Fixed
- *Wallbox card*: the lines to the wallbox no longer look broken while no power flows.

## 0.7.0
### New
- *Wallbox card* (beta): a dashboard card drawn with Home Assistant's own elements and theme
  colors, with the status, charging power, session, alerts, start and stop, unlock and the
  charge mode, plus where the power comes from when the inverter's sensors are set. It is
  loaded with the integration: add it from *Add card > THOR Wallbox*.

## 0.6.4
### Fixed
- After a change made from Home Assistant (e.g. *General - Warm-up*), the entity no longer
  goes back to the old value for a couple of minutes: the settings are read again only once
  the charger has applied the change.
- A login reply whose result code comes as text is understood.

## 0.6.3
### Changed
- *Advanced - ECO grid limit* is available only while *Advanced - Solar mode* is ECO, the
  only mode that uses it.

## 0.6.2
### New
- *Working mode* (diagnostic): the mode the charger actually runs, as it confirms it, e.g.
  PV Linkage with grid import or surplus only.

### Changed
- Settings are read once more about 2 minutes after a change made from Home Assistant, once
  the charger has confirmed it (it takes about a minute), instead of up to 5 minutes later.
- With debug logging enabled, every request to Growatt's cloud and its reply is logged,
  with credentials, the session token and the Wi-Fi name masked, to diagnose commands the
  charger rejects.
- README: a *Troubleshooting* section, and *PV Linkage - Grid import power* follows the
  charger while grid import is on, also when changed in Growatt's settings.

## 0.6.1
### New
- *PV Linkage - Grid import*: turns grid import on (at *PV Linkage - Grid import power*) or
  off (PV surplus only). The power is kept in Home Assistant while grid import is off, and
  is sent right away while it is on.

### Changed
- The last session has its own entities: *Last charge* (end), *Last charge - Start*,
  *Duration*, *Energy* and *Cost*, instead of attributes of *Session - Last charge*.

## 0.6.0
### New
- *Unlock connector*: unlocks the cable at the charger while no charge is in progress.
- *Advanced - Auto unlock connector* (disabled by default): the charger unlocks the cable
  once it is unplugged from the EV.
- *Session - Progress*: how much of the session's limit, or of the smart Boost energy, is
  reached.
- *Session - Last charge*: end of the last session, with its start, duration, energy and
  cost; the session sensors reset once a session is over.
- Diagnostics: *Time zone* (with the daylight saving period), *Network connection*, *Network
  mode*, *Protection temperature*, and the meter's bus address on *Meter type*.
- A warning in Repairs while the charger's clock differs from Home Assistant's: Off-peak
  slots, Boost windows and scheduled starts would run at the wrong time.
- `tools/probe_thor.py` also dumps the installer-protected settings, the time-slot power
  limits, the last sessions and the time zone list, and masks personal data (account name,
  serial numbers, network details, site) so its output can be attached to an issue.

### Changed
- While a session is open (charging, suspended or finishing), the charge mode, Boost, the grid
  import, the Off-peak slots and Fast limits and scheduled starts can no longer be changed;
  the change is refused with a message. General settings can still change at any time.
- In RFID authorization mode, remote start and stop are refused (scheduled starts are still
  sent).
- *General - Load balancing* is unavailable in PV Linkage.
- *Charge mode* offers only the modes the charger supports.
- On a charger shared with the account, settings and the charge mode are read-only.
- *General - Max current* goes up to 16 A on 3.6 kW and 11 kW chargers.
- *LCD display* is now *Advanced - LCD display*, an installer setting disabled for new
  installs, and exists only on chargers with a display (it is removed from the others).
- When no charger is found during setup, the message suggests checking the username.

### Fixed
- The result of start, stop and scheduled start commands is read from `type` as well as
  `code`, so a command the charger rejects is reported as an error.
- An invalid grid import (e.g. without a grid sampling device) is reported as a validation
  error instead of an unexpected one.

## 0.5.3
### Changed
- The integration icon has rounded corners.

## 0.5.2
### New
- Integration icon, shown by Home Assistant 2026.3 or newer.
- README header with icon and badges.

## 0.5.1
### Changed
- In Italian, Boost is shown as "Boost" again (it was "Incremento" in 0.5.0).

## 0.5.0
### New
- *General - Warm-up*: once the EV is full, the charger keeps supplying power so it can
  preheat in cold weather.

### Changed
- Entity names are grouped so related entities sit together on the device page:
  *General* (every mode), *Fast*, *PV Linkage*, *Off-peak*, *Boost* (manual / smart),
  *Session* and *Advanced*. Existing entity ids are unchanged.
- "Reservation" is now called "scheduled start" in entity names, the status and the
  `cancel_reservation` action (its id is unchanged).
- In Italian, Boost is shown as "Incremento".

## 0.4.2
### Fixed
- Reservations are read from the reservation list (`/ocpp/api/ReserveNow`), while one is
  pending or listed and with the settings otherwise, and right after scheduling or cancelling;
  if the list cannot be read, the last one is kept and the rest of the data still updates.
  *Next reservation* shows the reservation's displayed limit value.
- Status: the reservation states `Accepted` and `ReserveNow` now read as Reserved instead of
  unknown.
- Online now follows the status (off when Unavailable or unknown) instead of a cloud flag
  whose meaning is unverified.
- Switching mode now starts PV Linkage with Boost off, manual Boost type and no grid import,
  and Off-peak always with the smart Boost type, instead of reusing values from the previous
  mode. PV Linkage without a grid sampling device is refused.
- Off-peak slots that overlap, including slots sharing a start/end minute, are refused.
- Cost and energy limits accept any value above 0 (were 0.5 minimum, 500 / 200 maximum).
- Tariff is unknown when no tariff slot covers the current time outside a session, instead
  of showing 0.
- Re-entering the password no longer reloads the integration twice (two logins in a few
  seconds, which Growatt may rate limit). Only a new polling interval reloads it.
- Starting and stopping a charge no longer re-reads the charger settings.
- A malformed charger entry from the cloud is skipped instead of failing the whole update.
- A duration limit under 1 minute is rejected instead of being sent as 0 minutes.
- An unreadable saved setting starts empty instead of breaking the entity.

## 0.4.1
### Fixed
- Limit, start time and Boost settings no longer show made-up values: the charger does not
  keep them, so they start empty until you set them. Using a value that was never set reports
  an error instead of sending a default.
- Values saved by previous versions are discarded once after updating.
- Off-peak slots no longer fall back to a made-up 23:00-07:00 slot.

## 0.4.0
### New
- Off-peak slots: up to 3 (*Off-peak - Slot n from / to*); a slot whose start equals its end
  is unused. Sent at once while in Off-peak, otherwise used when switching to it. Slots beyond
  the third, set outside Home Assistant, are kept.

### Changed
- Settings are grouped by name: *Fast*, *PV Linkage*, *Off-peak*, *Boost*, *Advanced*.
  Existing entity ids are unchanged.
- Commands that do not apply to the current mode are unavailable. Scheduled charging works
  in Fast only.
- Off-peak always uses smart Boost.

## 0.3.0
### New
- Scheduled charging: stop at a cost, energy or duration limit; start now, at a time or every
  day; cancel reservations. As entities and as the `start_charging` and `cancel_reservation`
  actions.
- Boost in PV Linkage and Off-peak (manual window or smart energy by a departure time), as a
  switch with its settings and as the `set_boost` action.
- Sensors: Session limit, Next reservation, Grid sampling device, Meter type.
- Polling interval option (30-600 s).

### Changed
- Gentler on Growatt's cloud: one login at a time with a 5-minute pause after a failed login,
  settings read every 5 minutes, last values kept for 5 minutes on errors or rate limiting
  while polling slows down.

## 0.2.0
### New
- Charge mode is selectable: Fast, PV Linkage or Off-peak.
- Grid import power for PV Linkage (0 = PV surplus only).

### Changed
- The first authorization mode option is now labelled "APP/RFID", as in the THOR manual.
- Solar mode (FAST / ECO / ECO+) and ECO grid limit are disabled by default for new
  installations.

### Upgrading
- The old Charge mode sensor is replaced by the Charge mode select: remove the leftover
  sensor from *Settings > Entities*.

## 0.1.1
### Fixed
- Tariff showed 0 when not charging; it now reads the price of the current time slot.

## 0.1.0
- First release: charger status, power, current, voltage, session energy / duration / cost,
  tariff, online and cable lock; remote start / stop; max current, load balancing, LCD
  display, solar mode and authorization mode.
