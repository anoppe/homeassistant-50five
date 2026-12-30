# 50Five EV Charger Integration for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![GitHub Release](https://img.shields.io/github/release/anoppe/homeassistant-50five.svg)](https://github.com/anoppe/homeassistant-50five/releases)
[![License](https://img.shields.io/github/license/anoppe/homeassistant-50five.svg)](LICENSE)

[![paypal](https://www.paypalobjects.com/en_US/NL/i/btn/btn_donateCC_LG.gif)](https://www.paypal.com/donate/?hosted_button_id=V5M5CCGQF2NCJ)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=anoppe&repository=homeassistant-50five&category=Integration)

## Project status

> [!CAUTION]
> **This integration no longer works.** The maintainers of the 50Five API are actively blocking it.
>
> Please explore [Platzii/homeassistant-evcnet](https://github.com/Platzii/homeassistant-evcnet) instead.

This project is an independent Home Assistant custom integration and is not affiliated with, sponsored by, or endorsed by 50Five or its parent company.

This custom integration allows you to monitor and control your 50Five EV charger from Home Assistant.

## Features

- **Charger Status Monitoring**: View the current status of your charger channel
- **Access Configuration**: See authorization mode, access type, and map publication status
- **Home Charging Compensation (HCC)**: View HCC status and tariff
- **Active Transaction Monitoring**: Track energy delivered, duration, and cost during charging
- **Reservation Status**: View active reservations
- **Start Transaction**: Button to initiate a charging session
- **Total Energy**: A lifetime energy total that only goes up, for daily bar charts and the Energy dashboard. See [Total Energy](#total-energy).
- **Charge cards per car**: Name your charge cards, see which card started the last session and how much energy each card used. See the [charge card guide](docs/charge-cards.md).

## Total Energy

The **Total Energy** sensor adds up the energy of every finished charging session.
Unlike the *(30 days)* sensors, it never goes down, so Home Assistant can show how
much was charged per day, week or month.

- **Starting value:** the energy of the last 30 days at the moment you install this
  version. From then on, each new session is added once.
- **When energy is counted:** a session is added once it appears in the 50Five
  charging history, up to 10 minutes after it ends. All of its energy counts at that
  moment, so a session from 22:00 to 06:00 shows up on the day it ends.
- **Energy dashboard:** add it under **Settings → Dashboards → Energy → Individual
  devices**.

A bar per day for the last 30 days:

```yaml
type: statistics-graph
title: Charged per day
entities:
  - sensor.50five_charger_1234567890_total_energy
stat_types:
  - change
period: day
chart_type: bar
days_to_show: 30
```

Home Assistant builds these statistics once an hour, so the first bars can take up to
an hour to appear.

## Installation

### Manual Installation

1. Copy the `custom_components/fifty_five` folder to your Home Assistant `custom_components` directory
2. Restart Home Assistant
3. Go to **Settings** → **Devices & Services** → **Add Integration**
4. Search for "50Five EV Charger"
5. Enter your credentials and charger information

### HACS Installation

1. Open HACS in Home Assistant
2. Click on **Integrations**
3. Click the three dots in the top right corner and select **Custom repositories**
4. Add this repository URL and select **Integration** as the category
5. Click **Add**
6. Search for "50Five EV Charger" and install it
7. Restart Home Assistant
8. Configure the integration as described above

## Configuration

During setup, you'll need to provide:

| Field | Description |
|-------|-------------|
| **Email / Username** | Your 50Five app username, or your email address if you have no separate username |
| **Password** | Your 50Five account password |

If no charger is found, check that it is visible in the 50Five mobile app with the
same login; the integration uses the app's API, not the evc-net.com web portal. If
it is missing there too, contact 50Five support. An email address that is also used
as the username is a known cause. The manual form needs internal 50Five IDs, not the
charger or connector number from the portal.

### Authentication recovery

Expired sessions are retried automatically. If authentication still fails, Home
Assistant prompts you to reauthenticate the integration under **Settings >
Devices & Services**. Enter your current email/username and password in the prompt.
Credentials are saved only after successful authentication and a check that the
existing charger is accessible. The integration then reloads, preserving your
charger configuration and entity IDs. Temporary connection failures do not prompt
you to replace your credentials.

### Charge card privacy

Charge card numbers authorize charging, so they are never exposed in entity
states, attributes or logs. The **Charge Card** select labels cards as
`Card <n> (<provider>, ••••<last 4>)`, and the full number is only used internally
to start a transaction. The former *Charge Cards Details* sensor has been removed
(the *Charge Cards* count sensor remains); its registry entry is cleaned up
automatically. Historical states recorded before this change remain in the
recorder until purged, e.g. via the `recorder.purge_entities` action.

## Example Dashboard Card

```yaml
type: entities
title: 50Five Charger
entities:
  - entity: sensor.50five_charger_channel_status
  - entity: sensor.50five_charger_authorization_mode
  - entity: sensor.50five_charger_hcc_enabled
  - entity: sensor.50five_charger_active_transaction_energy
  - entity: sensor.50five_charger_active_transaction_duration
  - entity: switch.50five_charger_charging
```

### Charging History Card

```yaml
type: entities
title: Charging History
entities:
  - entity: sensor.50five_charger_transactions_30_days
  - entity: sensor.50five_charger_total_energy_30_days
  - entity: sensor.50five_charger_total_cost_30_days
  - entity: sensor.50five_charger_last_transaction_date
  - entity: sensor.50five_charger_last_transaction_energy
  - entity: sensor.50five_charger_last_transaction_cost
```

## Automation Examples

### Start charging when car is plugged in

```yaml
automation:
  - alias: "Start charging when car is plugged in"
    trigger:
      - platform: state
        entity_id: sensor.50five_charger_channel_status
        to: "Occupied"
    condition:
      - condition: state
        entity_id: switch.50five_charger_charging
        state: "off"
    action:
      - service: switch.turn_on
        target:
          entity_id: switch.50five_charger_charging
      - service: notify.mobile_app
        data:
          message: "Car plugged in - charging started!"
```

### Notify when charging is complete

```yaml
automation:
  - alias: "Notify when charging is stopped"
    trigger:
      - platform: state
        entity_id: switch.50five_charger_charging
        from: "on"
        to: "off"
    action:
      - service: notify.mobile_app
        data:
          message: "Your car has stopped charging!"
```

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

This project is licensed under the MIT License.

## Disclaimer

This integration is not officially affiliated with 50Five. Use at your own risk.
