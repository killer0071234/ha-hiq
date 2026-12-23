# HIQ-Home for Home Assistant

[![GitHub Release][releases-shield]][releases]
[![hacs][hacsbadge]][hacs]
[![License][license-shield]](LICENSE)
[![Codecov][codecov-shield]][codecov]
[![Quality scale: Platinum][quality-shield]][quality]
[![Project Maintenance][maintenance-shield]][user_profile]

Control your **HIQ home automation** from Home Assistant: lights, blinds,
thermostats, scenes and the diagnostics of HIQ controllers (Cybro-2 / Cybro-3
PLCs running the HIQ software from Robotina d.o.o. / Cybrotech).

- **Local only.** Talks to the controllers in your network, no cloud.
- **Set up in the UI.** Controllers in the network are found automatically.
- **No extra server needed.** Connects to the controllers directly over A-bus
  (UDP 8442). The CybroScgiServer is still supported.
- **Lights** with brightness, RGB and white temperature, **blinds** with
  position, **thermostats**, **scenes**, a **weather station**, a power meter
  and diagnostics.
- **Custom sensors, binary sensors, selects and numbers** for any variable of the controller.
- **Actions** to send smartphone events (presence, alarm clock, charger, ...)
  to the controller.

**Requires Home Assistant 2026.10 or newer.**

---

## Use cases

- **One app for the house.** Switch and dim the HIQ lights, move the blinds and
  start scenes from Home Assistant dashboards, voice assistants and the
  Companion app, next to devices of other brands.
- **HIQ wall buttons for anything.** A short or long press on an HIQ input
  starts a Home Assistant automation, e.g. one that switches a Zigbee lamp or
  starts the music.
- **Presence without the HIQ app.** Home Assistant tells the controller when
  someone is home, from the location of the persons, as the HIQ app does on the
  home Wi-Fi. See [Presence](#presence).
- **Automations across systems.** Set thermostat presets from a calendar, close
  the blinds when the weather station measures strong wind, or turn off the
  lights when the alarm system is armed.
- **Keep an eye on the installation.** Error flags, supply voltages, the scan
  time and the power meter of the controllers as sensors, for notifications
  and the history.

## Installation

### Marketplace (recommended, Home Assistant 2026.11 and newer)

Since Home Assistant 2026.11, HACS is built into Home Assistant as the
**Marketplace**. There is nothing to install first.

[![Open your Home Assistant instance and open this repository in the Marketplace.][hacs-integration-badge]][hacs-integration]

1. Click the button above, or go to **Settings → Marketplace** and search for
   **HIQ-Home**.
2. The first time you open the Marketplace, confirm with
   **I understand the risks and agree**.
3. Open **HIQ-Home** and select **Install**, check the version and select
   **Install** again.
4. Home Assistant opens the setup of the integration right away, no restart
   needed. Continue with [Adding a controller](#adding-a-controller).

Updates show up under **Settings → Updates**. After an update, restart Home
Assistant (a repair offers to do it for you).

**Coming from HACS?** Nothing to do: Home Assistant moves HACS and everything
installed with it to the Marketplace when it starts after the update to
2026.11. HIQ-Home stays installed and keeps getting updates.

### HACS (Home Assistant 2026.10)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.][hacs-integration-badge]][hacs-integration]

1. Install [HACS](https://hacs.xyz/) if you don't have it yet.
2. Click the button above, or search for **HIQ-Home** in HACS.
3. Click **Download**, then restart Home Assistant.

### Manual

[![Download the latest release][download-shield]][download]

1. Download [`hiq.zip`][download] of the latest release (or of an
   [older release][releases]).
2. Unpack it to `custom_components/hiq/` in your Home Assistant configuration
   directory (where `configuration.yaml` is).
3. Restart Home Assistant.

<!-- 0.7.0 and older link to #prerequisites -->
<a id="prerequisites"></a>

## Adding a controller

[![Open your Home Assistant instance and start setting up a new integration.][config-flow-badge]][config-flow]

**Settings → Devices & services → Add integration → HIQ-Home**, then choose how
Home Assistant reaches the controller:

|                  | Directly over the network (recommended)                 | Through the CybroScgiServer                                |
| ---------------- | ------------------------------------------------------- | ---------------------------------------------------------- |
| How              | Home Assistant talks A-bus to the controller (UDP 8442) | Home Assistant asks a CybroScgiServer, which talks A-bus   |
| Extra software   | none                                                     | a running scgi server                                      |
| Setup            | Pick the controller from the list of found controllers  | Enter host and port of the scgi server and the NAD         |
| Controller pushes changes | yes                                            | no                                                         |
| Use when         | Home Assistant is in the same network as the controllers | The controller can't be reached directly (other site, NAT) |

Only controllers running the HIQ program are listed. Any other controller can
still be added by entering its address (NAD).

### Direct connection

What the network needs:

- Home Assistant and the controllers in the **same network segment**. The
  controllers are found by broadcast. For a controller in another segment or
  VLAN, enter its IP address when adding it.
- In **Docker**, Home Assistant needs `network_mode: host`. With published ports
  only, broadcasts don't arrive: enter the IP address of every controller.
- If an **A-bus password** is set in the controller, enter it when adding it.
  If it changes later, Home Assistant asks for the new one under **Settings →
  Devices & services**.
- **UDP port 8442** free on the Home Assistant host, see
  [Troubleshooting](#port-8442-is-used-by-another-app).

### Through the CybroScgiServer

The scgi server must run before the controller is added. Use one of:

- the Home Assistant app CybroScgiServer
  [![Open this app in your Home Assistant instance.][addon-badge]][addon]
- the Docker image [![dockerhub][scgi-docker-shield]][scgi-docker]
- a manual install from source.

### After setup

- **New controllers are found on their own.** Once one controller is set up,
  the integration searches the network after Home Assistant starts and every
  15 minutes. New controllers show up under **Settings → Devices & services →
  Discovered**. A controller that gets its IP address by DHCP (Cybrotech MAC
  address `00:CB:00:…`) is also found when it connects to the network.
- **Moving from the scgi server to the direct connection.** When the search
  finds a controller that is set up through the scgi server, it offers to
  connect it directly. Entities and custom entities stay. The
  connection can also be changed with **Reconfigure** in the menu of the entry,
  in both directions.
- **IP address changes are followed.** Controllers added without an IP address
  are searched by broadcast again when they stop answering. For a controller
  with a fixed IP address, the search, DHCP or a frame from the controller
  shows the new address. It is only stored if the controller doesn't answer
  at its old address twice, 2 minutes apart, and answers at the new one.
  So no other device can take the place of a controller that is running or
  restarting. If the controller is gone longer (switched off, cable
  unplugged), a device in the network could still take its address: A-bus
  can't tell a fake answer from a real one. A DHCP reservation in the router
  avoids the change, and the protection below applies.
- **A new program is picked up.** When a new program is sent to the
  controller, the entry is reloaded, so entities, units and button events
  match the new program. Devices of units the new program doesn't have stay:
  delete them on their device page (**⋮ → Delete**). Devices of the current
  program can't be deleted, except those of a unit with `general_error` set,
  which is skipped: its device comes back by itself once the unit works again.
- **The controller sends its events.** A controller running the HIQ program
  sends button presses and scene and presence changes to Home Assistant at
  once. Button presses become `event` entities (disabled by default, enable
  the inputs you use). After an event, all values are read again (at most once
  a second), so states don't wait for the next poll. Needs UDP port 8442.
  Only frames from the controller's address are used, at most 10 button
  events a second.
- **A-bus has no real protection.** The password is short and sent unencrypted,
  and any device in the network can send frames. Keep the controllers and
  Home Assistant in a trusted network (or a separate VLAN), and don't use
  button events alone for doors, locks or alarm systems in a network that
  guests or other devices share.

## Entities

The integration scans the controller when it starts and creates entities for
the supported expansion units. A unit with `general_error` set is skipped.

| Platform        | What                                                               | Units                                                   |
| --------------- | ------------------------------------------------------------------ | ------------------------------------------------------- |
| `light`         | On / off, brightness, RGB, white temperature (depending on unit)   | LC-10-IQ, LC-8-IQ, LD-D10-IQ, LD-D8-IQ, LD-P4-IQ, LD-V4-IQ, Virtual LC |
| `cover`         | Open, close, stop, position                                        | BC-5-IQ, Virtual BC                                     |
| `event`         | Button presses: short / long press and release (direct connection) | inputs of LC-10-IQ, LC-8-IQ, LD units                   |
| `scene`         | Scenes of lights and blinds                                        | SC-4-IQ                                                 |
| `climate`       | Heating / cooling, setpoint, presets eco / comfort / boost         | TH-X-IQ                                                 |
| `weather`       | Temperature, humidity, pressure, wind                              | weather station of the controller                       |
| `sensor`        | Temperatures, humidity, power meter, diagnostics                   | controller, expansion units, TH                         |
| `binary_sensor` | Presence, nighttime, error flags                                   | controller, expansion units, TH                         |
| `number`, `select`, `switch`, `button` | Parameters of thermostats, HVAC and outputs | TH, HVAC, LC / LD / BC outputs                         |

Diagnostic and parameter entities are **disabled by default**. Enable the ones
you need on the entities page of the integration.

**→ [Full entity reference][entities-doc]** with every entity, its controller
variable and its default.

## Custom entities

Any variable of the controller can become a sensor, a binary sensor, a select or a
number.

[![Open your Home Assistant instance and show an integration.][integration-badge]][integration]

On the HIQ-Home integration, click **Configure → Add custom entity**, then:

- **Sensor**: pick the variable and a name.
- **Binary sensor**: pick the variable, a name, optionally a device class
  (e.g. window, motion, problem) and a template that decides when it is on.
  The template gets the raw value as `value`; the default
  `{{ value | float(0) != 0 }}` is on for every value except 0. Examples:

  ```text
  {{ value | float(0) == 0 }}                  inverted: on for 0
  {{ value | int(0) > 100 }}                   on above 100
  {{ value | int(0) != 1 }}                    on for every value except 1
  {{ value | int(0) | bitwise_and(4) > 0 }}    on when bit 2 is set
  ```

  The form shows a preview with the result for the current value, like the
  template helper. An unknown value (`?`) or a template error makes the binary
  sensor unknown.
- **Select**: pick an integer variable, a name and the options. Each option is
  `label=value`, e.g. for `cXXXX.heating_mode`:

  ```text
  off=0
  eco=1
  comfort=2
  frost=-1
  ```

  Choosing an option writes its value to the variable. The select shows the
  option of the current value (`unknown` if no option has it). Labels and values
  must be unique, negative values are allowed.
- **Number**: pick an integer or real variable, a name, the range (minimum, maximum,
  step) and the scale factor; unit, device class and the display (input box or
  slider) are optional. The number shows `variable × scale` and writes
  `value ÷ scale`, e.g. with scale `0.1` the variable `cXXXX.th00_setpoint`
  = `215` shows 21.5 °C, and 22 °C writes `220`. Minimum, maximum and step are
  in the shown unit. For an integer (`int`, `long`) variable they must be whole
  multiples of the scale (0.5 with scale 0.1, not 0.25 or 0.05). A `real`
  variable takes any value: step 0.01 with scale 1 writes e.g. `2.37`.
  Defaults: 0 to 100 in steps of 1, scale 1, input box.

An array variable is listed once with its range, e.g. `scene_status[0..31]`:
enter the element in **Array index** (e.g. `3` for `scene_status[3]`). Leave the
field empty for other variables.

Custom entities belong to the `cXXXX custom` device and are enabled by default.
Change them with **Configure custom entity** (the variable is fixed) and delete
them with **Remove custom entities**.

## Presence

Home Assistant can send the smartphone presence signal for you, like the HIQ
app does on the home Wi-Fi. In the entry's **Configure** menu choose
**Presence**, then pick one or more **persons** and the **zones** that count as
home (default: Home).

- While at least one of the persons is in one of the zones, the signal
  (`cXXXX.smartphone_presence_signal`) is written with every refresh of the
  controller, and at once when someone comes home.
- When everybody left, nothing more is written: the controller turns presence
  off after its timeout (`presence_timeout`, default 300 s), as with the app.
- The controller only uses the signal when `presence_phone_enable` is on. If it
  is off, a repair in **Settings → System → Repairs** turns it on.
- Leave the persons empty to stop sending the signal.

The location comes from the persons' trackers, e.g. the Home Assistant
Companion app.

## Actions

Forward smartphone events to the controller, or write any variable. Target a
HIQ-Home binary sensor or a device of the controller: the action writes to the
controller the target belongs to, also after renaming the entity. A target
whose controller isn't loaded is an error.

| Action                  | What it does                                                                     |
| ----------------------- | -------------------------------------------------------------------------------- |
| `hiq.presence_signal`   | Sends the smartphone presence signal                                             |
| `hiq.home_event`        | Sends the smartphone home event                                                  |
| `hiq.alarm_event`       | Sends the alarm clock event (alarm clock rings)                                  |
| `hiq.precede_event`     | Sends the event `time` minutes before the alarm clock, e.g. to preheat the house |
| `hiq.charge_on_event`   | Sends the charger connected event                                                |
| `hiq.charge_off_event`  | Sends the charger disconnected event                                             |
| `hiq.write_tag`         | Writes `value` to the variable `tag` (without the `cNAD.` prefix)                |

```yaml
action: hiq.write_tag
target:
  entity_id: binary_sensor.system_c1000_diagnostic_presence
data:
  tag: smartphone_presence_signal
  value: 1
```

## Data updates

- **Polling.** The values of the entities are read every **5 s** from a
  directly connected controller, or through an scgi server on the Home
  Assistant host (the CybroScgiServer app). Through an scgi server on another
  host, every **10 s**. Of the entity variables, only those of enabled
  entities are read. A few variables the integration needs itself are always
  read, such as the program timestamp, and with [Presence](#presence) its
  settings. To change the interval, open the integration's **Configure** menu,
  choose **Update interval** and enter 1 to 120 seconds; leave the field empty
  to go back to the default. With Presence set up, keep it well below the
  controller's presence timeout (default 300 s), as the signal is sent with
  every refresh.
- **Pushed by the controller** (direct connection only). Button presses, scene
  and presence changes arrive at once. After such an event all values are read
  again, at most once a second.
- **Searching the network.** New controllers and changed IP addresses are
  looked for when Home Assistant starts and every 15 minutes, see
  [After setup](#after-setup).
- **New program.** When the controller gets a new program, the entry reloads
  and the entities are set up again from it.
- **Units that work again.** A unit skipped for its error (`general_error`, or
  `meter_error` of the power meter) is checked with every poll. Once it has
  worked for 3 polls in a row, the entry reloads and adds its device and
  entities.

## Known limitations

- **A-bus has no real protection.** The password is short and sent
  unencrypted, and any device in the network can send frames. See
  [After setup](#after-setup).
- **Button events and pushed changes need the direct connection** and UDP port
  8442. While another app holds the port, values are only polled, see
  [Troubleshooting](#port-8442-is-used-by-another-app).
- **Controllers are found by broadcast**, only in the network segment of Home
  Assistant. In other segments, VLANs or Docker without host networking, enter
  the IP address.
- **Only the HIQ program is fully supported.** Other programs can be added by
  NAD, their variables can be used with custom entities.
- **Units with `general_error` set have no entities** while the error is set.
  They are added by themselves a few polls after the unit works again.
- **A thermostat can't be switched off on its own.** Heating, cooling or off is
  set for all thermostats with the HVAC mode of the controller.
- **The weather station has no condition** (sunny, rainy, ...): the weather
  entity shows the measured values only.
- **At most 10 button events a second** are taken from a controller, more are
  dropped.

## Troubleshooting

### Port 8442 is used by another app

The CybroScgiServer and the Cybro Edge Toolkit apps use UDP port 8442 too.
While such an app runs, the integration leaves the port to it and uses another
one: polling works, but the controllers can't push data to Home Assistant, so
there are no button events.

A repair under **Settings → System → Repairs** names the app and offers to stop
it (and to turn off its start on boot). Entries that still use the scgi server
of that app stop working then, so **switch them to the direct connection
first**. If the port is freed in another way, the integration takes it within
15 minutes.

### The controller isn't found

- Is Home Assistant in the same network segment as the controller? If not,
  enter the IP address when adding it.
- Docker without `network_mode: host`: enter the IP address.
- Only controllers running the HIQ program are listed. Add others by NAD.

### An entity is missing

- Many entities are disabled by default, see [Entities](#entities).
- Units with `general_error` set are skipped. Fix the unit: it is added by
  itself a few polls after it works again.
- Some parameter entities are additions to the HIQ functionality and not
  supported by the stock HIQ firmware.

For debug logs and reporting problems, see [DEBUGGING.md][debugging].

## Removing the integration

1. Go to **Settings → Devices & services → HIQ-Home**.
2. Open the **⋮** menu of each controller entry and select **Delete**. Its
   devices, entities and custom entities are removed. Nothing is changed in the
   controller.
3. To remove the files as well: installed from the Marketplace or HACS, open
   **HIQ-Home** there and remove it. Installed manually, delete
   `custom_components/hiq/`. Then restart Home Assistant.

## Tested devices

| HIQ software | Controller                 | Connection                                     | Home Assistant |
| ------------ | -------------------------- | ---------------------------------------------- | -------------- |
| HC-HIQ 6.1.1 | Cybro-3                    | direct                                         | OS 2026.10.4   |
| HC-HIQ 3.0.3 | Cybro-3, firmware 3.2.3    | cybroscgiserver 3.1.3 in a Docker container    |                |

Running it on other hardware? Please tell us in an issue.

## Contributing

Contributions are welcome, see the
[contribution guidelines](https://github.com/killer0071234/ha-hiq/blob/master/CONTRIBUTING.md).

## Credits

The code template was taken from [@amosyuen](https://github.com/amosyuen)'s
[ha-tplink-deco][ha_tplink_deco] integration.

---

[addon-badge]: https://my.home-assistant.io/badges/supervisor_addon.svg
[addon]: https://my.home-assistant.io/redirect/supervisor_addon/?addon=85493909_cybroscgiserver&repository_url=https%3A%2F%2Fgithub.com%2Fkiller0071234%2Fha-addon-repository
[codecov-shield]: https://img.shields.io/codecov/c/github/killer0071234/ha-hiq/master.svg?style=for-the-badge
[codecov]: https://app.codecov.io/gh/killer0071234/ha-hiq
[config-flow-badge]: https://my.home-assistant.io/badges/config_flow_start.svg
[config-flow]: https://my.home-assistant.io/redirect/config_flow_start/?domain=hiq
[debugging]: https://github.com/killer0071234/ha-hiq/blob/master/DEBUGGING.md
[download-shield]: https://img.shields.io/github/downloads/killer0071234/ha-hiq/latest/hiq.zip.svg?style=for-the-badge&label=download%20hiq.zip
[download]: https://github.com/killer0071234/ha-hiq/releases/latest/download/hiq.zip
[entities-doc]: https://github.com/killer0071234/ha-hiq/blob/master/docs/entities.md
[ha_tplink_deco]: https://github.com/amosyuen/ha-tplink-deco
[hacs]: https://hacs.xyz
[hacsbadge]: https://img.shields.io/badge/HACS-Default-orange.svg?style=for-the-badge
[hacs-integration-badge]: https://my.home-assistant.io/badges/hacs_repository.svg
[hacs-integration]: https://my.home-assistant.io/redirect/hacs_repository/?owner=killer0071234&repository=ha-hiq
[integration-badge]: https://my.home-assistant.io/badges/integration.svg
[integration]: https://my.home-assistant.io/redirect/integration/?domain=hiq
[license-shield]: https://img.shields.io/github/license/killer0071234/ha-hiq.svg?style=for-the-badge
[maintenance-shield]: https://img.shields.io/badge/maintainer-@killer0071234-blue.svg?style=for-the-badge
[quality-shield]: https://img.shields.io/badge/quality%20scale-platinum-e5e4e2.svg?style=for-the-badge
[quality]: https://github.com/killer0071234/ha-hiq/blob/master/custom_components/hiq/quality_scale.yaml
[releases-shield]: https://img.shields.io/github/release/killer0071234/ha-hiq.svg?style=for-the-badge
[releases]: https://github.com/killer0071234/ha-hiq/releases
[scgi-docker-shield]: https://img.shields.io/badge/dockerhub-cybroscgiserver-brightgreen.svg?style=for-the-badge
[scgi-docker]: https://hub.docker.com/r/killer007/cybroscgiserver
[user_profile]: https://github.com/killer0071234
