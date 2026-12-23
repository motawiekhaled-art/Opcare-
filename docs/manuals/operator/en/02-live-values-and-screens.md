# Live values and screens

## Live values

**Live values** lists every source of data (a controller, a meter gateway, a building management system) and the values
it delivers. Each value shows:

- the **value** and its unit;
- **when** it was last read;
- its **quality**: good, uncertain, or bad. A bad value (for example a device that stopped answering) is shown in grey
  with the reason. It is never shown as if it were good.

Click a source to see all its values. Click a value to see its **history**: drag over the chart to zoom, and choose
the period (last hour, 24 hours, 7 days, or your own dates). History is kept in full detail for two years, and as
hourly and daily summaries for longer.

The **events** list on the right shows what happened to the sources: connected, a device not answering, back again.

## Screens

**Screens** are drawings of your plant: the pump station, the substation, a building's floors. On them the equipment
shows its live state:

- **green:** running;
- **grey:** stopped;
- **red:** an alarm;
- **blinking:** an alarm nobody has acknowledged yet.

Click a piece of equipment to open its card: its values, its open alarms and its work orders. A screen updates by
itself; you never need to reload the page.

**Wall mode** shows screens full-screen for a control-room display, changing screen every few seconds. Open a screen
and choose **Wall**.

> Note: screens show values; they do not send commands. Commands, where your site uses them, are under **Control** and
> need their own permission.

## When a value looks wrong

1. Check its **quality and time**. An old time means the device is not answering.
2. Look at the source's **events** for "not answering" or "disconnected".
3. Compare with another reading of the same thing, for example the tank level and the pumps that fill it.
4. If the value is wrong but fresh, the device or its configuration needs a look: open a work order.
