# AP_10 Setup Guide

## Required Software

- Archipelago 0.6.7 or newer.
- The AP_10 apworld, placed in your Archipelago `custom_worlds` folder.

No separate game download is needed -- the game ships inside the apworld and
runs in Python.

## Generating a game

1. Create a YAML for AP_10 (the options page or the template will produce
   one).
2. Generate and host as normal.

## Joining

Launch the AP_10 client from the Archipelago Launcher and connect with your
slot name.

## Options worth knowing

- **Starting Draws** is the strongest difficulty knob by a wide margin. Low
  values make Extra Draw items the spine of the run.
- **Skip Card Items** (default 4) each put a Skip in your hand at the start of
  every hand. What a Skip does is set by **Skip Mode**: under `dig` it looks
  at the top three cards for free, under `deny` it costs a computer player a
  turn -- so they are worth a lot under `dig` and little under `deny`.
