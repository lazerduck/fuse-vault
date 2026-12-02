# Fuse Vault PCB v4 case test fit

Print candidate from Fusion design **fuse-vault v15**, for PCB revision **v4**.
This is a test-fit export, not a replacement for the previous print set or
a release. Physical fit has not been verified.

- The v15 lid and Back and Select were re-exported from the saved design.
- The base, D-pad, screen support, collar and end caps reuse the unchanged
  parts from the v14 print set.
- The screen support is unchanged; there is no new retention lip in this set.

Import the STLs in millimetres at 100%. The parts are in print orientation.
For the base and lid, import the grey shell first, then use **Add part >
Load** for the orange and white inlays from that same folder to preserve
their alignment. In Bambu Studio, avoid multi-file import for the small
inlays: it may interpret them as inches.

On the assembled PCB, check that Back and Select move freely and return,
and all four D-pad directions click and release with the taller v4
switches. Do not force the lid closed or load the display with the lid.
