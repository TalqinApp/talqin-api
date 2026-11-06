"""The production server's core: no big model, no PyTorch. It serves the Quran (text and sounds), the streaming model
the devices run, and follows the reciters whose device cannot run it, with the same small model and the same
tracker as the devices (tracker.py, the Python copy of packages/tracker's tracker.ts). Mistakes are judged by the big
model on another server (talqin.api, the judge), later."""
