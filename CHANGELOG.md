# Changelog

## 1.0.0 — 2026-12-27

- First release: a systemd service that watches the kernel log (MCE, EDAC, PCIe AER, APEI/GHES/BERT, Memory failure,
  NMI) and sends events to Telegram.
- A burst of lines (gaps ≤ 3 s) is one event and one message; one category at most once per 10 minutes, the rest as a
  summary.
- False MCE records of kernels 6.18–7.0 on AMD Zen 3 (unpopulated SMCA banks: "Bank N is reserved", IPID 0) are sent
  silently with a note.
- Journal cursor: after a restart or reboot the service reads what it missed, including lines written before a crash.
- Queue of unsent messages (no connection to Telegram → retry every 5 minutes, marked "delayed"); optional
  `TG_API_URL`.
- Commands `watch`, `scan`, `test`, `selftest`; `install.sh`, `deploy.sh`; 21 tests, ShellCheck.
