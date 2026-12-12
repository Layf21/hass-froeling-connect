[![hacs_badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)

# Home Assistant - Froeling Connect integration

This is a custom component to allow you to manage and controll your Fröling devices in Home Assistant using the unofficial API.  
This component is currently in beta. It works for me, but it may be unstable. It might take some time for me to get around to implementing fixes as I am rather busy right now.

### Features

* Automatically discovers your facilities and components
* Monitor and set parameters 
* Groups entities into devices
* Compatible with all Fröling components (in theory)
* Uses persistent token and only reauthenticates when necessary
* Configuration via UI
* Completely async
* Notifications (warnings/faults from Fröling Connect) as entities and events, see below

### Issues

I am aware of these issues/missing features and I am planning to fix/implement them soon.  

* This is an unofficial implementation of the api. Updates from Fröling may break this component.
* I can't test this component for every possible Fröling setup. There may be errors I have not anticipated.
* Maybe there is an api ratelimit I am not aware of. Waits 0.5s between api calls.
* Not all parameters are implemented. Known missing:
   - Dates
   - Ignition
   - "Heating circuit operating mode can be edited"  
  
  Skipped parameters are logged in debug mode. Open an issue to report any further missing parameters.

### TODO:

Most of these do not impact the functionality of the integration.

- [ ] Centralize the platform-distribution (what platform for what parameter)
- [ ] Give every entity device class (manual map)
- [ ] Handle internet unavailable
- [ ] Disable less popular entities by default
- [ ] Use `available` property
- [ ] Optimize api calls: don't fetch disabled components
- [ ] Implement Code Tests (started: notification tests in `tests/`)
- [ ] Clean entity and device registry when parameters disappear/change
- [ ] Comment/Type and clean code

### Notifications

Notifications shown in the Fröling Connect app (e.g. "ash box full") are polled every 5 minutes.
Each facility device gets these entities:

| Entity | Description |
|---|---|
| `sensor.<facility>_last_notification` | Short description of the newest notification (e.g. "Check fuel outfeeder"), falling back to its full text (body) or subject. Attributes: `notification_id`, `code`, `severity`, `timestamp`, `unread`, `subject`, `message` (full text), `solutions` (possible causes and solutions from Fröling: list of `reason`, `solution`), `recent_notifications` (the 5 newest notifications without connection losses, newest first: `id`, `timestamp`, `severity`, `code`, `subject`, `description`, `solutions`, `unread`) |
| `sensor.<facility>_last_warning_fault` | Short description of the newest warning, error or alarm (fallback as above), so later info notifications do not hide it. Attributes as the last notification sensor, without `recent_notifications` |
| `sensor.<facility>_unread_notifications` | Number of unread notifications (diagnostic) |
| `binary_sensor.<facility>_unread_warning_fault` | On while the newest warning, error or alarm is unread |
| `sensor.<facility>_last_connection_loss` | Time of the latest "boiler lost connection to the Connect server" notification (diagnostic) |
| `event.<facility>_notification` | Fires once per new notification. Event types: `info`, `warning`, `error`, `alarm`, `unknown`. Event data as the sensor attributes |

Notes:
* The API has no "active/resolved" state for notifications, only read/unread. Only the newest warning/error/alarm
  counts for the binary sensor (older unread ones are ignored). It turns off once that notification is marked as read
  in the Fröling Connect app, not when the cause is fixed.
  Likewise, the last warning/fault sensor keeps showing the newest problem until a newer one arrives.
* `severity` and the event type are the API's `notificationType`, lower-cased.
* "Lost connection to the Connect server" notifications (errors without error id) happen almost nightly and are
  never followed by a "reconnected" notification. They fire no event, are not shown as last notification and do
  not affect the binary sensor; see the
  `last_connection_loss` sensor instead.
* The notification text (body) needs one extra request per notification. It is fetched once for the 5 newest
  notifications, the newest warning/fault and new ones (at most 5 per poll), then cached. If that request fails, the subject is used and the body is fetched on the
  next poll, so the sensor state can change from subject to description. Use the event entity to trigger automations.
* `message`, `solutions` and `recent_notifications` are not stored in the recorder (state history). The `description` is the
  text after "Beschreibung:" in the body; while a body is not fetched yet, the text of the same error code is used.
* Notifications that already exist when Home Assistant starts do not fire events. Notifications created while
  Home Assistant was not running are not reported as events.

Example automation:

```yaml
triggers:
  - trigger: state
    entity_id: event.my_facility_notification
conditions:
  - condition: template
    value_template: "{{ trigger.to_state.attributes.event_type in ['warning', 'error', 'alarm'] }}"
actions:
  - action: notify.notify
    data:
      message: "Fröling: {{ trigger.to_state.attributes.message }}"
```

### Development

```bash
pip install -r requirements_test.txt
pytest
```

> ### DISCLAIMER:
> I am not responsible for any damage that may arise from using this software.  
> Use at your own risk.

## Installation (HACS) - Highly Recommended

1. Have HACS installed, this will allow you to easily update
2. Add [https://github.com/Layf21/hass-froeling-connect](https://github.com/Layf21/hass-froeling-connect) as a custom
   repository as Type: Integration
3. Click install in the Integration tab
4. Restart HA
5. Navigate to _Integrations_ in the config interface.
6. Click _ADD INTEGRATION_
7. Search for _Fröling Connect_
   **NOTE:** If _Fröling Connect_ does not appear, hard refresh the browser (ctrl+F5) and search again
9. Enter your email, password & language when prompted.
10. Click _SUBMIT_

