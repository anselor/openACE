# Roadmap

What openACE does not do yet, and what is planned. Order within a group is not fixed.

## Next update

- **Cold pull on ACE-fed heads.** The WonderMaker+ guided cold pull works on hand-fed heads now. For an
  ACE-fed head, openACE needs to take the cut strand left in the tube back to the ACE once the head is
  clear.

## Planned

- **RFID tags.** Read Anycubic spool tags, so material and colour fill in by themselves; later, write
  tags.
- **Change filament on one head while another prints**, and preparing the next spool in advance.
- **Clog and air-print detection** from the head sensors and the ACE's own feed counts.
- **Guided filament change for hand-fed heads.**
- **Translucent, gradient and multi-colour filament** in the filament records.

## Later

- Snapmaker U1 support. openACE recognises the U1 but cannot drive it yet, so it refuses to start
  there.
- An openACE screen of its own, and Fluidd integration.
- Filament units other than the ACE.
- Spoolman sync, and pressure advance stored per spool.

## Not planned

- **Planning which slot gets which filament.** The slicer does that.
- **ACE firmware flashing.** Use the tools made for it.

## Known limitations

- **ACE Pro (first generation)** has not been tested on hardware. Its humidity reading is not
  supported, so humidity-based drying is ACE 2 Pro only.
- **When a spool runs out**, openACE switches only to another slot that feeds the **same head** and has
  the same maker, material and colour set. It never moves the print to a different head.
- **A hand-fed head** must be emptied by hand before an ACE slot can load into it.

Tell us which of these matter to you. A concrete use case is what usually settles the order.
