# BRAHMA Defensive AI Threat Monitoring

Initial defensive telemetry analysis module.

- `defense_engine.py`: explainable, deterministic risk scoring and response recommendations.
- `test_defense_engine.py`: focused unit tests.

This is a detection/assessment foundation only. It does not perform active scanning,
penetration testing, exploitation, traffic blocking, credential revocation, or automatic
isolation. Signals must be supplied by trusted, authorized telemetry adapters.

Run tests:

```bash
python -m unittest test_defense_engine.py -v
```

Do not use the score as the sole basis for high-impact automated response. Calibrate
thresholds against representative benign and malicious telemetry before production use.
