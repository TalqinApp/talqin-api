"""The production server's core: no big model, no PyTorch. It serves the Quran (text and sounds), the streaming model
the devices run: each device follows its reciter itself. Mistakes are judged by the big model on another server
(talqin.api, the judge), relayed through here."""
