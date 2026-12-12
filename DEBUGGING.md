# Debugging

## General Steps

Enable debug logging in the UI, no restart needed:

1. Go to **Settings → Devices & services → HIQ-Home**.
2. Open the **⋮** menu and select **Enable debug logging**.
3. Reproduce the problem.
4. Open the **⋮** menu again and select **Disable debug logging**. Home
   Assistant then downloads the log file.

This logs the integration and `cybro`, the library that talks to the scgi
server or the controller.

To log the start of Home Assistant as well, add these lines to
`configuration.yaml` instead and restart:

```yaml
logger:
  logs:
    custom_components.hiq: debug
    cybro: debug
```

## Diagnostics

Attach the diagnostics to a bug report: they show the connection, the
controller and the values the entities read.

1. Go to **Settings → Devices & services → HIQ-Home**.
2. Open the **⋮** menu of the entry and select **Download diagnostics**.

The A-bus password and the persons of the presence signal are replaced by
`**REDACTED**`. IP addresses and the custom entities are included.

## Additional Debugging

If the debug logs show that a call is failing because of one of the following reasons:

- Error response from scgi server
- Timed out

## Direct connection

If a controller doesn't answer (`no answer from cXXXX`):

- Check the NAD, and that the controller runs a program (e.g. in CyPro).
- Broadcasts only reach the local network segment. For another segment or
  VLAN, enter the IP address of the controller (Reconfigure in the menu of
  the entry).
- Home Assistant in Docker needs `network_mode: host`, else enter the IP
  address.
- A firewall between Home Assistant and the controller must let UDP port
  8442 through, in both directions.
- If the controller refuses the requests with `DENIED` (debug log:
  `cXXXX answered DENIED`), the A-bus password of the entry is wrong or
  missing. Home Assistant then asks for it under **Settings → Devices &
  services**. Other answers, such as `NOT_READY` or `NO_PROG`, are not about
  the password: check the controller and its program.

The debug log shows `cXXXX sent a socket from <ip>` for every socket frame
of a configured controller. If there are none although the controller sends
sockets, check the repair "UDP port 8442 is used by …" (another app holds
the port).
