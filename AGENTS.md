# iWatch-use

- Read README.md before changing the implementation.
- This is a local Apple Watch Mirroring adapter for iPhone-use, not a watchOS app.
- Keep upstream iPhone-use pinned in vendor/iphone-use. Do not modify its source.
- Keep device configuration, calibration and screenshots outside this repository.
- All phone operations, including the context check before a watch action, must hold the upstream operation.lock and reuse its session cache.
- Never map a watch Crown/side button to an iPhone hardware button.
- Run `python3 -m unittest discover -s tests -v` and `python3 scripts/check.py` after changes.
- A passing fixture test does not prove real Apple Watch compatibility. Record real-device validation separately.
